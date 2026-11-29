import json
import tempfile
import unittest
from hashlib import sha256
from pathlib import Path
from shutil import rmtree
from unittest.mock import patch

import anyio

from torappu.config import Config
from torappu.core.client import Client
from torappu.core.story_archive import update_story_archive
from torappu.core.tasks.base import UpstreamFailed
from torappu.core.tasks.gamedata import gamedata
from torappu.core.tasks.story_archive import story_archive
from torappu.models import Version

OLD = "23-09-03-22-22-41-2c49c2"
LATE = "24-01-12-07-52-32-80033a"
NEW = "26-11-13-06-37-23_892866"
SAME_SECOND = "26-11-13-06-37-23-89286612"
EMPTY = "26-11-30-12-03-15-89000000"


def file_record(version: str, content: bytes) -> dict[str, str | int]:
    return {
        "res_version": version,
        "sha256": sha256(content).hexdigest(),
        "size": len(content),
    }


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
                "schema_version": 1,
                "folded_versions": [OLD, NEW],
                "files": {
                    "activities/scene": file_record(NEW, newest),
                    "obt/removed": file_record(OLD, old_only),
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
        self.assertFalse((self.story.parent / ".gamedata-ready.json").exists())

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
        self.assertEqual(index["files"], {"real": file_record(NEW, b"inside")})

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
                "late": file_record(LATE, b"historical"),
                "scene": file_record(NEW, b"new"),
            },
        )

    def test_repeat_run_is_idempotent(self):
        self.write(NEW, "story/scene.txt", b"new")
        update_story_archive(self.gamedata, NEW)
        existing = self.index.read_bytes()
        with patch("torappu.core.story_archive._write_atomic") as write:
            update_story_archive(self.gamedata)
            update_story_archive(self.gamedata, NEW)
        write.assert_not_called()
        self.assertEqual(self.index.read_bytes(), existing)

    def test_revisits_the_current_version_after_partial_historical_input(self):
        self.write(NEW, "story/scene.txt", b"new")
        update_story_archive(self.gamedata)
        self.write(NEW, "story/extra.txt", b"added by successful decode")

        update_story_archive(self.gamedata, NEW)

        self.assertEqual(
            (self.story / "extra.txt").read_bytes(), b"added by successful decode"
        )

    def test_same_timestamp_identical_files_have_deterministic_provenance(self):
        self.write(SAME_SECOND, "story/scene.txt", b"same")
        update_story_archive(self.gamedata)
        self.write(NEW, "story/scene.txt", b"same")

        update_story_archive(self.gamedata)

        index = json.loads(self.index.read_bytes())
        self.assertEqual(index["folded_versions"], [SAME_SECOND, NEW])
        self.assertEqual(index["files"]["scene"], file_record(NEW, b"same"))

    def test_same_timestamp_conflict_preserves_index_and_bytes(self):
        self.write(NEW, "story/scene.txt", b"first")
        update_story_archive(self.gamedata)
        before = self.index.read_bytes()
        rmtree(self.gamedata / NEW)
        self.write(SAME_SECOND, "story/scene.txt", b"second")

        with self.assertRaisesRegex(
            ValueError, rf"conflicting story script 'scene'.*{NEW}.*{SAME_SECOND}"
        ):
            update_story_archive(self.gamedata)

        self.assertEqual((self.story / "scene.txt").read_bytes(), b"first")
        self.assertEqual(self.index.read_bytes(), before)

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
            {"added": file_record(NEW, b"added"), "scene": file_record(NEW, b"new")},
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
            finally:
                await client.aclose()

        anyio.run(run)
        self.assertTrue(self.index.is_file())


if __name__ == "__main__":
    unittest.main()
