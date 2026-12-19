"""Fold decoded story scripts into the cumulative archive and its index."""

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

StoryFile = ArchivedFile
StoryIndex = ArchiveIndex


def _scripts(version_dir: Path) -> Iterator[tuple[str, Path]]:
    story = version_dir / "story"
    if not story.is_dir(follow_symlinks=False):
        return
    for directory, subdirs, names in story.walk(on_error=raise_walk_error):
        if directory == story:
            subdirs[:] = [name for name in subdirs if name.lower() != "[uc]info"]
        for name in names:
            path = directory / name
            if path.suffix.lower() == ".txt" and path.is_file(follow_symlinks=False):
                yield (
                    path.relative_to(story).as_posix().lower().removesuffix(".txt"),
                    path,
                )


STORY_ARCHIVE_SPEC = ArchiveSpec(
    label="story",
    item_singular="story script",
    item_plural="story scripts",
    subdir="story",
    suffix=".txt",
    index_name=".index.json",
    lock_name=".story-archive.lock",
    collect=_scripts,
)


def update_story_archive(
    gamedata_dir: Path, current_version: str | None = None
) -> None:
    """Fold new version directories and revisit the just-decoded version, if any."""
    update_gamedata_archive(gamedata_dir, STORY_ARCHIVE_SPEC, current_version)


@task("StoryArchive", priority=1)
async def story_archive(
    res_version: Annotated[str | None, decoded_version("story")], config: Config
) -> None:
    await run_sync(update_story_archive)(config.gamedata_dir, res_version)
