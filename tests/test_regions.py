import json
import sys
import unittest
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, patch

import anyio
import httpx2
from click.testing import CliRunner
from pydantic import ValidationError

from torappu import AssetBundleClient, Config, Region, Version, archive_gamedata
from torappu.cli import cli
from torappu.core import GAMEDATA_TASKS, run_pipeline
from torappu.core.client import Client
from torappu.core.regions import latest_version
from torappu.core.tasks.gamedata import DECODING_MARKER, READY_MARKER, publish_latest
from torappu.core.tasks.level_archive import update_level_archive
from torappu.core.tasks.story_archive import update_story_archive
from torappu.regions import ENDPOINTS, regional_schemas

VERSION = Version(client_version="38.7.61", res_version="26-12-23-18-38-41_516567")


class RegionalGamedataTests(unittest.TestCase):
    def setUp(self):
        storage = TemporaryDirectory()
        self.addCleanup(storage.cleanup)
        self.root = Path(storage.name)
        self.config = Config(storage_dir=self.root, region=Region.CN)

    def test_region_scopes_and_overrides(self):
        self.assertEqual(self.config.gamedata_dir, self.root / "asset" / "gamedata")
        self.assertEqual(self.config.assetbundle_dir, self.root / "assetbundle")
        configs = [self.config.for_region(r) for r in Region]
        for prop in (
            "gamedata_dir",
            "raw_dir",
            "assetbundle_dir",
            "hot_update_list_dir",
        ):
            self.assertEqual(len({getattr(c, prop) for c in configs}), len(Region))
        self.assertEqual(self.config.for_region("jp").region, Region.JP)
        self.assertEqual(self.config.region, Region.CN)
        with self.assertRaises(ValidationError):
            Config.model_validate({"region": "unknown"})
        override = Config(region=Region.TW, fbs_dir=self.root / "custom")
        self.assertEqual(override.gamedata_schemas([]), override.fbs_dir)

    def test_region_profile_and_table_mismatch(self):
        (self.root / "jp").mkdir()
        catalog = {
            "regions": {"JP": "shared"},
            "profiles": {
                "shared": {
                    "directory": "jp",
                    "tableHashes": {"gamedata/excel/test": "abcdef"},
                }
            },
        }
        (self.root / "regions.json").write_text(json.dumps(catalog))
        self.assertEqual(
            regional_schemas(self.root, Region.JP, {"gamedata/excel/testabcdef"}),
            self.root / "jp",
        )
        for assets in [set(), {"gamedata/excel/test000000"}]:
            with self.assertRaisesRegex(ValueError, "JP schema mismatch"):
                regional_schemas(self.root, Region.JP, assets)

    def test_android_version_and_bundle_origins(self):
        for region, host in [
            (Region.TW, "ak-tw.hg-cdn.com"),
            (Region.EN, "ark-us-static-online.yo-star.com"),
            (Region.KR, "ark-kr-static-online-1300509597.yo-star.com"),
            (Region.JP, "ark-jp-static-online.yo-star.com"),
        ]:
            config = self.config.for_region(region)
            url = ENDPOINTS[region].version
            client = AssetBundleClient(VERSION.res_version, config)
            self.addCleanup(anyio.run, client.aclose)
            self.assertEqual(client.asset_url.host, host)
            if region == Region.TW:
                self.assertEqual(url.host, "ak-conf-tw.gryphline.com")
            else:
                self.assertEqual(url.host, host)
            response = httpx2.Response(
                200,
                request=httpx2.Request("GET", url),
                json={"resVersion": VERSION.res_version, "clientVersion": "38.7.61"},
            )
            with patch.object(httpx2.AsyncClient, "get", return_value=response) as get:
                self.assertEqual(anyio.run(latest_version, config), VERSION)
                self.assertEqual(get.call_args.args[0], url)

    def test_same_version_has_independent_cumulative_content(self):
        for region in (Region.TW, Region.EN):
            root = self.config.for_region(region).gamedata_dir
            snapshot = root / VERSION.res_version
            for name in ("story/a.txt", "levels/b.json"):
                file = snapshot / name
                file.parent.mkdir(parents=True)
                file.write_text(region.value)
            (snapshot / READY_MARKER).touch()
            update_level_archive(root, VERSION.res_version)
            update_story_archive(root, VERSION.res_version)
        for region in (Region.TW, Region.EN):
            root = self.config.for_region(region).gamedata_dir
            for name in ("story/a.txt", "levels/b.json"):
                self.assertEqual((root / "all" / name).read_text(), region.value)
        self.assertFalse((self.config.gamedata_dir / "all").exists())

    @unittest.skipIf(sys.platform == "win32", "no latest symlinks on Windows")
    def test_regional_backfill_does_not_roll_back_latest(self):
        root = self.config.for_region("JP").gamedata_dir
        old, new = "26-06-01-01-01-01_abcd", VERSION.res_version
        for version in (old, new):
            (root / version).mkdir(parents=True)
        for version in (old, new, old):
            anyio.run(publish_latest, root, version)
        self.assertTrue((root / "latest").samefile(root / new))
        self.assertFalse((self.config.gamedata_dir / "latest").exists())

    def test_retry_partial_stages_and_skip_complete_snapshot(self):
        config = self.config.for_region(Region.KR)
        root = config.gamedata_dir
        snapshot = root / VERSION.res_version
        snapshot.mkdir(parents=True)
        with (
            patch(
                "torappu.core.regions.latest_version", AsyncMock(return_value=VERSION)
            ),
            patch(
                "torappu.core.regions.run_pipeline", AsyncMock(return_value=[])
            ) as run,
        ):
            (snapshot / READY_MARKER).touch()
            (snapshot / DECODING_MARKER).touch()
            anyio.run(archive_gamedata, config)
            self.assertEqual(run.call_args.kwargs["include"], GAMEDATA_TASKS)
            (snapshot / DECODING_MARKER).unlink()
            anyio.run(archive_gamedata, config)
            self.assertNotIn("GameData", run.call_args.kwargs["include"])
            update_story_archive(root, VERSION.res_version)
            update_level_archive(root, VERSION.res_version)
            run.reset_mock()
            anyio.run(archive_gamedata, config)
            run.assert_not_called()
            anyio.run(partial(archive_gamedata, config, force=True))
            self.assertEqual(run.call_args.kwargs["include"], GAMEDATA_TASKS)

    def test_no_graphics_prefetch_for_gamedata_only(self):
        with (
            patch.object(Client, "init", new_callable=AsyncMock) as init,
            patch.object(Client, "diff", return_value=[]),
            patch("torappu.core.discover_tasks", return_value={}),
        ):
            anyio.run(
                partial(
                    run_pipeline, VERSION, include=GAMEDATA_TASKS, config=self.config
                )
            )
            init.assert_awaited_once_with(prefetch_anon=False)

    def test_cli_deduplicates_regions_and_keeps_going_after_failure(self):
        sync = AsyncMock(side_effect=[RuntimeError("unavailable"), VERSION])
        with patch("torappu.core.regions.archive_gamedata", sync):
            result = CliRunner().invoke(
                cli,
                [
                    "gamedata",
                    "--region",
                    "tw",
                    "--region",
                    "JP",
                    "--region",
                    "TW",
                ],
            )
        self.assertEqual(result.exit_code, 1)
        self.assertEqual(
            [c.args[0].region for c in sync.await_args_list], [Region.TW, Region.JP]
        )
        self.assertIn("Failed regions: TW", result.output)
