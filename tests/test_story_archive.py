import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from shutil import rmtree
from unittest.mock import AsyncMock, patch

import anyio

from torappu.config import Config
from torappu.core.client import Client
from torappu.core.tasks import story_archive as story_archive_module
from torappu.core.tasks.base import UpstreamFailed
from torappu.core.tasks.gamedata import DECODING_MARKER, READY_MARKER, gamedata
from torappu.core.tasks.story_archive import story_archive, update_story_archive
from torappu.log import logger
from torappu.models import Version

OLD = "23-09-03-22-22-41-2c49c2"
OLD_PEER = "23-09-03-22-22-41_abcdef"
LATE = "24-01-12-07-52-32-80033a"
NEW = "26-11-13-06-37-23_892866"
SAME_SECOND = "26-11-13-06-37-23-89286612"
EMPTY = "26-11-30-12-03-15-89000000"


class StoryArchiveTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.config = Config(storage_dir=Path(directory.name))
        self.gamedata = self.config.gamedata_dir
        self.gamedata.mkdir(parents=True)
        self.story = self.gamedata / "all" / "story"
        self.index = self.story.parent / ".index.json"

    def write(self, version: str, path: str, content: bytes) -> Path:
        target = self.gamedata / version / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
        return target

    def test_folds_unmarked_versions_into_normalized_paths(self):
        newest = b"\xef\xbb\xbfnew\r\n"
        old_only = b"historical script\n"
        # The old version is written last, so mtime gives the wrong winner.
        self.write(NEW, "story/Activities/Scene.TXT", newest)
        self.write(OLD, "story/activities/scene.txt", b"old")
        self.write(OLD, "story/obt/removed.txt", old_only)
        self.write(OLD, "story/[uc]info/activities/scene.txt", b"UI text")
        self.write(EMPTY, "story/story_variables.json", b"{}")
        self.write(OLD, "excel/table.txt", b"not a script")
        self.write("latest", "story/latest.txt", b"alias")
        self.write("invalid", "story/invalid.txt", b"not a resource version")

        update_story_archive(self.gamedata)

        self.assertEqual((self.story / "activities/scene.txt").read_bytes(), newest)
        self.assertEqual((self.story / "obt/removed.txt").read_bytes(), old_only)
        self.assertEqual(
            json.loads(self.index.read_bytes()),
            {
                "schema_version": 2,
                "folded_versions": [OLD, NEW],
                "files": {
                    "activities/scene": {"res_version": NEW},
                    "obt/removed": {"res_version": OLD},
                },
            },
        )
        self.assertEqual(
            {
                path.relative_to(self.story).as_posix()
                for path in self.story.rglob("*.txt")
            },
            {"activities/scene.txt", "obt/removed.txt"},
        )
        self.assertFalse((self.story.parent / READY_MARKER).exists())

    def test_symlink_inputs_are_skipped(self):
        source = self.write("invalid", "story/script.txt", b"outside")
        real_story = self.write(NEW, "story/real.txt", b"inside").parent
        for link, target, is_dir in [
            (self.gamedata / OLD, source.parent.parent, True),
            (self.gamedata / LATE / "story", source.parent, True),
            (real_story / "dir_link", source.parent, True),
            (real_story / "file_link.txt", source, False),
        ]:
            link.parent.mkdir(parents=True, exist_ok=True)
            try:
                link.symlink_to(target, target_is_directory=is_dir)
            except (NotImplementedError, OSError) as exc:
                self.skipTest(f"cannot create symlink: {exc}")

        update_story_archive(self.gamedata)

        index = json.loads(self.index.read_bytes())
        self.assertEqual(index["folded_versions"], [NEW])
        self.assertEqual(index["files"], {"real": {"res_version": NEW}})

    def test_late_older_version_adds_files_without_regressing_winner(self):
        self.write(NEW, "story/scene.txt", b"new")
        self.write(LATE, "story/[uc]info/scene.txt", b"UI text only")
        update_story_archive(self.gamedata)
        story_path = self.story / "scene.txt"
        old_stat = story_path.stat()
        rmtree(self.gamedata / NEW)

        self.write(LATE, "story/scene.txt", b"old")
        self.write(LATE, "story/late.txt", b"historical")
        update_story_archive(self.gamedata)

        self.assertEqual(story_path.read_bytes(), b"new")
        self.assertEqual(story_path.stat().st_mtime_ns, old_stat.st_mtime_ns)
        self.assertEqual((self.story / "late.txt").read_bytes(), b"historical")
        index = json.loads(self.index.read_bytes())
        self.assertEqual(index["folded_versions"], [LATE, NEW])
        self.assertEqual(
            index["files"],
            {
                "late": {"res_version": LATE},
                "scene": {"res_version": NEW},
            },
        )

    def test_repeat_run_is_idempotent(self):
        self.write(NEW, "story/scene.txt", b"new")
        update_story_archive(self.gamedata, NEW)
        existing = self.index.read_bytes()
        with patch.object(story_archive_module, "_replace_file") as replace_file:
            update_story_archive(self.gamedata)
            update_story_archive(self.gamedata, NEW)
        replace_file.assert_not_called()
        self.assertEqual(self.index.read_bytes(), existing)

    def test_updating_linked_scripts_preserves_the_original_files(self):
        original = self.write(OLD, "story/original.txt", b"original")
        self.story.mkdir(parents=True)
        symbolic = self.story / "symbolic.txt"
        hard = self.story / "hard.txt"
        try:
            symbolic.symlink_to(original)
            hard.hardlink_to(original)
        except (NotImplementedError, OSError) as exc:
            self.skipTest(f"cannot create file links: {exc}")
        self.write(NEW, "story/symbolic.txt", b"changed")
        self.write(NEW, "story/hard.txt", b"changed")
        same_input = self.write(NEW, "story/same.txt", b"same")
        same = self.story / "same.txt"
        same.hardlink_to(same_input)

        update_story_archive(self.gamedata, NEW)

        self.assertEqual(original.read_bytes(), b"original")
        self.assertFalse(symbolic.is_symlink())
        self.assertEqual(symbolic.read_bytes(), b"changed")
        self.assertEqual(hard.read_bytes(), b"changed")
        # GameData rewrites its outputs in place on a re-decode.
        self.assertEqual(same.stat().st_nlink, 1)
        same_input.write_bytes(b"rewritten")
        self.assertEqual(same.read_bytes(), b"same")

    def test_redecoding_a_partial_historical_version_repairs_its_scripts(self):
        self.write(OLD, "story/removed.txt", b"first line")
        self.write(OLD, "story/shared.txt", b"old")
        self.write(NEW, "story/shared.txt", b"new")
        update_story_archive(self.gamedata, NEW)

        self.write(OLD, "story/removed.txt", b"first line\nlast line")
        self.write(OLD, "story/extra.txt", b"added by successful decode")
        update_story_archive(self.gamedata, NEW)
        self.assertEqual((self.story / "removed.txt").read_bytes(), b"first line")

        update_story_archive(self.gamedata, OLD)

        self.assertEqual(
            (self.story / "removed.txt").read_bytes(), b"first line\nlast line"
        )
        self.assertEqual(
            (self.story / "extra.txt").read_bytes(), b"added by successful decode"
        )
        self.assertEqual((self.story / "shared.txt").read_bytes(), b"new")
        self.assertEqual(
            json.loads(self.index.read_bytes())["files"],
            {
                "removed": {"res_version": OLD},
                "extra": {"res_version": OLD},
                "shared": {"res_version": NEW},
            },
        )

    def test_upgrades_an_existing_index_without_the_original_version_directory(self):
        self.story.mkdir(parents=True)
        (self.story / "removed.txt").write_bytes(b"old")
        self.index.write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "folded_versions": [OLD],
                    "files": {
                        "removed": {"res_version": OLD, "sha256": "0" * 64, "size": 3}
                    },
                }
            )
        )

        update_story_archive(self.gamedata)

        self.assertEqual(
            json.loads(self.index.read_bytes()),
            {
                "schema_version": 2,
                "folded_versions": [OLD],
                "files": {"removed": {"res_version": OLD}},
            },
        )
        self.assertEqual((self.story / "removed.txt").read_bytes(), b"old")

    def test_same_timestamp_identical_files_have_deterministic_provenance(self):
        self.write(SAME_SECOND, "story/scene.txt", b"same")
        update_story_archive(self.gamedata)
        # An interrupted publication can leave the script ahead of its index.
        (self.story / "scene.txt").write_bytes(b"uncommitted newer script")
        self.write(NEW, "story/scene.txt", b"same")

        update_story_archive(self.gamedata)

        index = json.loads(self.index.read_bytes())
        self.assertEqual(index["folded_versions"], [SAME_SECOND, NEW])
        self.assertEqual(index["files"]["scene"], {"res_version": NEW})
        self.assertEqual((self.story / "scene.txt").read_bytes(), b"same")

    def test_redecoded_version_must_agree_with_its_same_second_peer(self):
        self.write(SAME_SECOND, "story/scene.txt", b"half")
        update_story_archive(self.gamedata)
        self.write(SAME_SECOND, "story/scene.txt", b"complete")
        self.write(NEW, "story/scene.txt", b"other")

        with self.assertRaisesRegex(ValueError, "conflicting story script 'scene'"):
            update_story_archive(self.gamedata, SAME_SECOND)
        self.assertEqual((self.story / "scene.txt").read_bytes(), b"half")

        self.write(NEW, "story/scene.txt", b"complete")
        update_story_archive(self.gamedata, SAME_SECOND)
        self.assertEqual((self.story / "scene.txt").read_bytes(), b"complete")
        self.assertEqual(
            json.loads(self.index.read_bytes())["files"]["scene"], {"res_version": NEW}
        )

    def test_same_timestamp_conflict_preserves_index_and_bytes(self):
        self.write(NEW, "story/scene.txt", b"first")
        update_story_archive(self.gamedata)
        before = self.index.read_bytes()
        rmtree(self.gamedata / NEW)
        self.write(SAME_SECOND, "story/scene.txt", b"other")

        with self.assertRaisesRegex(
            ValueError, rf"conflicting story script 'scene'.*{NEW}.*{SAME_SECOND}"
        ):
            update_story_archive(self.gamedata)

        self.assertEqual((self.story / "scene.txt").read_bytes(), b"first")
        self.assertEqual(self.index.read_bytes(), before)

    def test_missing_published_copy_is_restored_from_same_second_inputs(self):
        self.write(NEW, "story/scene.txt", b"first")
        update_story_archive(self.gamedata)
        rmtree(self.gamedata / NEW)
        (self.story / "scene.txt").unlink()
        self.write(SAME_SECOND, "story/scene.txt", b"other")
        warnings: list[str] = []
        handler = logger.add(warnings.append, level="WARNING", format="{message}")
        self.addCleanup(logger.remove, handler)

        update_story_archive(self.gamedata)

        self.assertEqual((self.story / "scene.txt").read_bytes(), b"other")
        self.assertEqual(
            json.loads(self.index.read_bytes())["files"]["scene"],
            {"res_version": SAME_SECOND},
        )
        self.assertEqual(len(warnings), 1)
        self.assertIn(f"'scene' from {NEW} is missing", warnings[0])
        self.assertIn(f"restoring it from {SAME_SECOND}", warnings[0])

    def test_normalized_case_collision_reports_conflicting_sources(self):
        self.write(NEW, "story/Activities/scene.txt", b"first")
        duplicate = self.gamedata / NEW / "story/activities/Scene.txt"
        if duplicate.exists():
            self.skipTest("requires case-sensitive paths")
        self.write(NEW, "story/activities/Scene.txt", b"second")

        with self.assertRaisesRegex(
            ValueError, r"conflicting story script 'activities/scene'"
        ):
            update_story_archive(self.gamedata)

        self.assertFalse(self.index.exists())
        self.assertFalse(self.story.exists())

    def test_failed_index_replacement_is_retried(self):
        self.write(OLD, "story/scene.txt", b"old")
        update_story_archive(self.gamedata)
        before = self.index.read_bytes()
        self.write(NEW, "story/scene.txt", b"new")
        self.write(NEW, "story/added.txt", b"added")

        replace = Path.replace

        def fail_index_replace(source: Path, target: Path) -> Path:
            if target == self.index:
                raise OSError("index write failed")
            return replace(source, target)

        with (
            patch.object(
                Path, "replace", autospec=True, side_effect=fail_index_replace
            ),
            self.assertRaisesRegex(OSError, "index write failed"),
        ):
            update_story_archive(self.gamedata)

        self.assertEqual(self.index.read_bytes(), before)
        self.assertEqual((self.story / "scene.txt").read_bytes(), b"new")
        self.assertEqual(list(self.index.parent.rglob("*.tmp")), [])

        update_story_archive(self.gamedata)
        index = json.loads(self.index.read_bytes())
        self.assertEqual(index["folded_versions"], [OLD, NEW])
        self.assertEqual(
            index["files"],
            {"added": {"res_version": NEW}, "scene": {"res_version": NEW}},
        )

    def test_interrupted_script_write_keeps_the_previous_script(self):
        self.write(OLD, "story/scene.txt", b"old")
        update_story_archive(self.gamedata, OLD)
        before = self.index.read_bytes()
        self.write(NEW, "story/scene.txt", b"complete")
        script = self.story / "scene.txt"
        replace = Path.replace

        def interrupt_replace(source: Path, target: Path) -> Path:
            if target == script:
                self.assertEqual(source.read_bytes(), b"complete")
                raise OSError("script write interrupted")
            return replace(source, target)

        with (
            patch.object(Path, "replace", autospec=True, side_effect=interrupt_replace),
            self.assertRaisesRegex(OSError, "script write interrupted"),
        ):
            update_story_archive(self.gamedata, NEW)

        self.assertEqual(self.index.read_bytes(), before)
        self.assertEqual(script.read_bytes(), b"old")
        self.assertEqual(list(self.story.parent.rglob("*.tmp")), [])
        update_story_archive(self.gamedata)
        self.assertEqual(script.read_bytes(), b"complete")
        self.assertEqual(
            json.loads(self.index.read_bytes())["files"]["scene"]["res_version"], NEW
        )

    def test_superseded_same_second_conflict_does_not_block_the_archive(self):
        self.write(NEW, "story/scene.txt", b"new")
        self.write(OLD, "story/scene.txt", b"a")
        self.write(OLD_PEER, "story/scene.txt", b"b")
        self.write(OLD_PEER, "story/old_only.txt", b"historical")

        update_story_archive(self.gamedata)

        self.assertEqual((self.story / "scene.txt").read_bytes(), b"new")
        self.assertEqual((self.story / "old_only.txt").read_bytes(), b"historical")
        index = json.loads(self.index.read_bytes())
        self.assertEqual(index["folded_versions"], [OLD, OLD_PEER, NEW])
        self.assertEqual(
            index["files"],
            {"old_only": {"res_version": OLD_PEER}, "scene": {"res_version": NEW}},
        )

    def test_finished_decode_without_scripts_is_folded(self):
        self.write(NEW, "story/scene.txt", b"new")
        self.write(EMPTY, "story/story_variables.json", b"{}")
        self.write(EMPTY, READY_MARKER, b"{}")
        self.write(LATE, "resource_manifest_idx.json", b"{}")

        update_story_archive(self.gamedata)

        # LATE has no marker, so its decode may still be in progress.
        self.assertEqual(
            json.loads(self.index.read_bytes())["folded_versions"], [NEW, EMPTY]
        )

    def test_directory_being_decoded_is_not_folded(self):
        self.write(NEW, "story/scene.txt", b"partial")
        decoding = self.write(NEW, DECODING_MARKER, b"")

        update_story_archive(self.gamedata, NEW)

        self.assertFalse((self.story / "scene.txt").exists())
        self.assertEqual(json.loads(self.index.read_bytes())["folded_versions"], [])
        decoding.unlink()
        update_story_archive(self.gamedata)
        self.assertEqual(json.loads(self.index.read_bytes())["folded_versions"], [NEW])

    def test_scripts_reach_the_disk_before_the_index(self):
        self.write(NEW, "story/act/scene.txt", b"new")
        events: list[tuple[str, Path]] = []
        sync_directory = story_archive_module._sync_directory
        replace = Path.replace

        def record_sync(path: Path) -> None:
            events.append(("sync", path))
            sync_directory(path)

        def record_replace(source: Path, target: Path) -> Path:
            events.append(("replace", target))
            return replace(source, target)

        with (
            patch.object(
                story_archive_module, "_sync_directory", side_effect=record_sync
            ),
            patch.object(Path, "replace", autospec=True, side_effect=record_replace),
        ):
            update_story_archive(self.gamedata)

        replaced = events.index(("replace", self.index))
        for before in [
            ("replace", self.story / "act/scene.txt"),
            ("sync", self.story / "act"),
            ("sync", self.story),
            ("sync", self.story.parent),
        ]:
            self.assertLess(events.index(before), replaced)
        self.assertEqual(events[replaced + 1 :], [("sync", self.story.parent)])

    def test_index_rejects_a_version_with_a_trailing_newline(self):
        self.story.mkdir(parents=True)
        self.index.write_text(
            json.dumps(
                {
                    "schema_version": 2,
                    "folded_versions": [f"{OLD}\n"],
                    "files": {},
                }
            )
        )

        with self.assertRaisesRegex(ValueError, "invalid story archive index"):
            update_story_archive(self.gamedata)

    def test_interrupted_redecode_is_not_archived_until_gamedata_succeeds(self):
        self.write(NEW, "story/scene.txt", b"complete")
        ready = self.write(NEW, READY_MARKER, b"{}")
        update_story_archive(self.gamedata, NEW)
        decoding = self.gamedata / NEW / DECODING_MARKER

        async def interrupted_decode(*args):
            self.assertTrue(decoding.exists())
            self.write(NEW, "story/scene.txt", b"partial")
            raise OSError("decode interrupted")

        async def finished_decode(*args):
            self.write(NEW, "story/scene.txt", b"repaired")

        async def run():
            client = Client(
                Version(client_version="test", res_version=NEW), None, self.config
            )
            client.asset_to_bundle = {"gamedata/story/scene.txt": "story.ab"}
            unpack = "torappu.core.tasks.gamedata._unpack_bundle"
            try:
                with patch.object(
                    client, "fetch_asset_bundle", AsyncMock(return_value="story.ab")
                ):
                    with (
                        patch(unpack, interrupted_decode),
                        self.assertRaises(ExceptionGroup),
                    ):
                        await gamedata.run(client, [])
                    self.assertTrue(ready.is_file())
                    # StoryArchive on its own, as with -e GameData.
                    await story_archive.run(client, [])
                    self.assertEqual(
                        (self.story / "scene.txt").read_bytes(), b"complete"
                    )

                    with patch(unpack, finished_decode):
                        await gamedata.run(client, [])
                    self.assertFalse(decoding.exists())
                    await story_archive.run(client, [])
                    self.assertEqual(
                        (self.story / "scene.txt").read_bytes(), b"repaired"
                    )
            finally:
                await client.aclose()

        anyio.run(run)

    @unittest.skipIf(sys.platform == "win32", "holds the lock with fcntl")
    def test_concurrent_runs_wait_for_the_lock(self):
        import fcntl

        self.write(NEW, "story/scene.txt", b"new")
        finished = threading.Event()

        def run():
            update_story_archive(self.gamedata)
            finished.set()

        worker = threading.Thread(target=run)
        with (self.gamedata / ".story-archive.lock").open("ab") as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            worker.start()
            self.assertFalse(finished.wait(0.2))
            self.assertFalse(self.index.exists())
        worker.join(5)

        self.assertTrue(finished.is_set())
        self.assertEqual(
            json.loads(self.index.read_bytes())["files"],
            {"scene": {"res_version": NEW}},
        )

    def test_pipeline_task_uses_successful_gamedata(self):
        self.assertGreater(story_archive.priority, gamedata.priority)
        self.write(NEW, "story/scene.txt", b"new")

        async def run():
            client = Client(
                Version(client_version="test", res_version=NEW), None, self.config
            )
            try:
                with self.assertRaises(UpstreamFailed):
                    await story_archive.run(client, [], [gamedata.name])
                self.assertFalse(self.index.exists())
                await story_archive.run(client, [])
                self.write(NEW, "story/scene.txt", b"replacement")
                await story_archive.run(client, [])
                self.assertEqual((self.story / "scene.txt").read_bytes(), b"new")

                self.write(NEW, READY_MARKER, b"{}")
                with self.assertRaises(UpstreamFailed):
                    await story_archive.run(client, [], [gamedata.name])
                self.assertEqual((self.story / "scene.txt").read_bytes(), b"new")
                await story_archive.run(client, [])
                self.assertEqual(
                    (self.story / "scene.txt").read_bytes(), b"replacement"
                )
            finally:
                await client.aclose()

        anyio.run(run)
        self.assertTrue(self.index.is_file())


if __name__ == "__main__":
    unittest.main()
