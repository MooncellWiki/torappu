import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import anyio

from torappu import Client, Config, SkipTask, Version
from torappu.core.tasks.avg import avg
from torappu.core.tasks.avg_effects import EffectPlan, avg_effects
from torappu.models import HotUpdateInfo


class AvgEffectsTests(unittest.TestCase):
    def setUp(self):
        storage = TemporaryDirectory()
        self.addCleanup(storage.cleanup)
        config = Config(storage_dir=Path(storage.name))
        self.output = avg_effects.raw_output_dir(config)
        self.output.mkdir(parents=True)
        current = Version(client_version="1", res_version="new")
        previous = Version(client_version="1", res_version="old")
        self.client = client = Client(current, previous, config)
        self.addCleanup(anyio.run, client.aclose)
        client.asset_to_bundle = {
            "avg/effects/battle/a": "battle",
            "avg/effects/battle/b": "battle",
            "avg/effects/image/c": "image",
        }
        client.bundle_dependencies = {
            "battle": ("material",),
            "material": ("texture",),
            "texture": ("anon/shared",),
            "image": ("anon/shared",),
            "anon/shared": (),
        }
        client.hot_update_list = HotUpdateInfo.model_validate(
            {
                "versionId": "new",
                "packInfos": [],
                "abInfos": [
                    {"name": name, "md5": "a" * 32}
                    for name in ("battle", "image", "material", "texture")
                ]
                + [{"name": "anon/shared", "md5": "abcd", "abSize": 20, "meta": 1}],
            }
        )
        client.ab_infos = {ab.name: ab for ab in client.hot_update_list.ab_infos}
        client.prev_hot_update_list = client.hot_update_list.model_copy(deep=True)
        for asset in client.asset_to_bundle:
            target = config.raw_dir / f"{asset}.avgfx.tar"
            target.parent.mkdir(exist_ok=True)
            target.write_bytes(b"old")

    def plan(self) -> EffectPlan:
        with patch.object(
            self.client, "fetch_asset_bundle", side_effect=AssertionError
        ):
            return anyio.run(avg_effects.resolve, self.client, self.client.diff())[
                "plan"
            ]

    def test_unchanged_short_signature_does_not_rebuild_everything(self):
        self.assertEqual([d.path for d in self.client.diff()], ["anon/shared"])
        with self.assertRaises(SkipTask):
            self.plan()

    def test_short_signature_or_size_change_rebuilds_dependents(self):
        shared = self.client.ab_infos["anon/shared"]
        for shared.md5, shared.ab_size in [("1234", 20), ("abcd", 21)]:
            self.assertEqual(len(self.plan().changed), 3)

    def test_source_or_transitive_dependency_change_rebuilds_shared_prefabs(self):
        for name in ("battle", "texture"):
            self.client.ab_infos[name].md5 = "b" * 32
            plan = self.plan()
            self.assertEqual(set(plan.changed), {"battle/a", "battle/b"})
            self.assertEqual(
                plan.bundles, ["anon/shared", "battle", "material", "texture"]
            )
            self.client.ab_infos[name].md5 = "a" * 32

    def test_missing_archive_only_rebuilds_that_prefab(self):
        (self.output / "battle/a.avgfx.tar").unlink()
        self.assertEqual(self.plan().changed, {"battle/a": "battle"})

    def test_full_export_needs_no_index_and_failed_packing_keeps_old_files(self):
        self.client.prev_hot_update_list = None
        plan = self.plan()
        with (
            patch.object(self.client, "fetch_asset_bundles", return_value=[]),
            patch("torappu.core.tasks.avg_effects.UnityPy.load"),
            patch("torappu.core.tasks.avg_effects.pack_effect") as pack,
        ):
            pack.side_effect = [b"new", ValueError("invalid prefab")]
            with self.assertRaisesRegex(ValueError, "invalid prefab"):
                anyio.run(avg_effects.func, self.client, self.output, plan)
            self.assertEqual((self.output / "battle/a.avgfx.tar").read_bytes(), b"old")
            pack.side_effect = None
            pack.return_value = b"new"
            anyio.run(avg_effects.func, self.client, self.output, plan)
            self.assertEqual((self.output / "battle/a.avgfx.tar").read_bytes(), b"new")
            self.assertFalse((self.output / "index.json").exists())

    def test_avg_refreshes_metadata_independently(self):
        path = self.output.parent / "metadata.json"
        path.write_bytes(b'{"effectMap":{"stale":"old"}}')
        anyio.run(avg.run, self.client, self.client.diff(), [avg_effects.name])
        self.assertNotIn("effectMap", json.loads(path.read_bytes()))
