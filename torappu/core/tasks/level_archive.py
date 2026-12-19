"""Fold decoded level data files into the cumulative archive and its index.

The game server only ships levels for currently active and permanent events;
once a limited-time event ends, its ``levels/activities/<event>/`` files leave
``gamedata/latest/levels``. This task accumulates decoded level JSONs across
resource versions under ``gamedata/all/levels/`` so retired stages remain
available.
"""

from collections.abc import Iterator
from pathlib import Path
from typing import Annotated

from torappu.config import Config
from torappu.core.utils.thread import run_sync

from .base import task
from .gamedata_archive import (
    ArchivedFile,
    ArchiveIndex,
    ArchiveSpec,
    decoded_version,
    raise_walk_error,
    update_gamedata_archive,
)

LevelFile = ArchivedFile
LevelIndex = ArchiveIndex

# Non-level directories under ``levels/``.
EXCLUDED_TOP_DIRS = frozenset({"enemydata"})
# Per-version metadata hash file at ``levels/levels_meta.json``.
LEVELS_META_FILE = "levels_meta.json"
# Pre-26-03-09 snapshots decoded every flatbuffer level in a directory to the
# schema filename ``prts___levels.json`` instead of each level's own name.
LEGACY_COLLIDED_LEVEL = "prts___levels.json"


def _levels(version_dir: Path) -> Iterator[tuple[str, Path]]:
    levels = version_dir / "levels"
    if not levels.is_dir(follow_symlinks=False):
        return
    for directory, subdirs, names in levels.walk(on_error=raise_walk_error):
        if directory == levels:
            subdirs[:] = [
                name for name in subdirs if name.lower() not in EXCLUDED_TOP_DIRS
            ]
        for name in names:
            lower_name = name.lower()
            if lower_name == LEGACY_COLLIDED_LEVEL:
                continue
            if directory == levels and lower_name == LEVELS_META_FILE:
                continue
            path = directory / name
            if path.suffix.lower() == ".json" and path.is_file(follow_symlinks=False):
                yield (
                    path.relative_to(levels).as_posix().lower().removesuffix(".json"),
                    path,
                )


LEVEL_ARCHIVE_SPEC = ArchiveSpec(
    label="level",
    item_singular="level file",
    item_plural="level files",
    subdir="levels",
    suffix=".json",
    index_name=".levels-index.json",
    lock_name=".level-archive.lock",
    collect=_levels,
)


def update_level_archive(
    gamedata_dir: Path, current_version: str | None = None
) -> None:
    """Fold new version directories and revisit the just-decoded version, if any."""
    update_gamedata_archive(gamedata_dir, LEVEL_ARCHIVE_SPEC, current_version)


@task("LevelArchive", priority=1)
async def level_archive(
    res_version: Annotated[str | None, decoded_version("level")], config: Config
) -> None:
    await run_sync(update_level_archive)(config.gamedata_dir, res_version)
