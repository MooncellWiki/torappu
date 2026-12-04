"""Fold decoded story scripts into the cumulative archive and its index."""

from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Literal
from uuid import uuid4

import anyio
from pydantic import BaseModel, Field

from torappu.config import Config
from torappu.core.di import Depends
from torappu.core.utils.path import RES_VERSION_PATTERN
from torappu.log import logger

from .base import TaskContext, UpstreamFailed, task
from .gamedata import gamedata

type ResourceVersion = Annotated[str, Field(pattern=RES_VERSION_PATTERN)]


class StoryFile(BaseModel):
    res_version: ResourceVersion


class StoryIndex(BaseModel):
    # Version 1 also stored a digest and byte count in each file record.
    schema_version: Literal[1, 2]
    folded_versions: list[ResourceVersion]
    files: dict[str, StoryFile]


@dataclass(frozen=True, slots=True)
class StorySource:
    version: str
    path: Path


def _read_index(path: Path) -> StoryIndex | None:
    if not path.exists(follow_symlinks=False):
        return None
    if not path.is_file(follow_symlinks=False):
        raise ValueError(f"expected a regular story archive index at {path}")
    try:
        return StoryIndex.model_validate_json(path.read_bytes())
    except ValueError as exc:
        raise ValueError(f"invalid story archive index {path}: {exc}") from exc


def _write_index(path: Path, index: StoryIndex) -> None:
    # Use the normal output umask so the service reading the shared volume can
    # serve these files. The temporary file is on the same filesystem as path.
    temporary = path.with_name(f".{uuid4().hex}.tmp")
    output = temporary.open("xb")
    try:
        with output:
            output.write((index.model_dump_json(indent=2) + "\n").encode())
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def _raise_walk_error(error: OSError) -> None:
    raise error


def _scripts(version_dir: Path) -> Iterator[tuple[str, Path]]:
    story = version_dir / "story"
    if not story.is_dir(follow_symlinks=False):
        return
    for directory, subdirs, names in story.walk(on_error=_raise_walk_error):
        if directory == story:
            subdirs[:] = [name for name in subdirs if name.lower() != "[uc]info"]
        for name in names:
            path = directory / name
            if path.suffix.lower() == ".txt" and path.is_file(follow_symlinks=False):
                yield (
                    path.relative_to(story).as_posix().lower().removesuffix(".txt"),
                    path,
                )


def _sources_at_timestamp(
    versions: list[Path], folded_versions: set[str]
) -> dict[str, list[StorySource]]:
    sources: dict[str, list[StorySource]] = defaultdict(list)
    for version_dir in versions:
        for key, path in _scripts(version_dir):
            sources[key].append(StorySource(version_dir.name, path))
            folded_versions.add(version_dir.name)
    return sources


def _select_source(key: str, sources: list[StorySource]) -> StorySource:
    if len(sources) == 1:
        return sources[0]
    # The timestamps are equal. Use the greatest version name for provenance
    # only after verifying that all sources agree on the bytes.
    winner = max(sources, key=lambda source: source.version)
    content = winner.path.read_bytes()
    for source in sources:
        if source != winner and source.path.read_bytes() != content:
            raise ValueError(
                f"conflicting story script {key!r} at the same resource timestamp: "
                f"{winner.version} ({winner.path}) and {source.version} ({source.path})"
            )
    return winner


def _ensure_directory(path: Path) -> None:
    path.mkdir(exist_ok=True)
    if not path.is_dir(follow_symlinks=False):
        raise ValueError(f"expected a real story archive directory at {path}")


def _publish_scripts(story: Path, sources: dict[str, StorySource]) -> None:
    _ensure_directory(story)
    directories = {story}
    for key, source in sorted(sources.items()):
        relative = Path(f"{key}.txt")
        directory = story
        for part in relative.parent.parts:
            directory /= part
            if directory not in directories:
                _ensure_directory(directory)
                directories.add(directory)

        target = directory / relative.name
        content = source.path.read_bytes()
        if target.is_file(follow_symlinks=False):
            if target.read_bytes() == content:
                continue
            # Other names for a hard-linked file must retain their own contents.
            if target.stat().st_nlink > 1:
                target.unlink()
        else:
            # A link may point back into a version directory.
            target.unlink(missing_ok=True)
        target.write_bytes(content)


def update_story_archive(
    gamedata_dir: Path, current_version: str | None = None
) -> None:
    """Fold new version directories and revisit the just-decoded version, if any.

    Existing snapshots with scripts are eligible without a readiness marker.
    The just-decoded version can add missing scripts and repair its previously
    published bytes. A newer version that supplied the same path still wins.
    """
    archive = gamedata_dir / "all"
    _ensure_directory(archive)
    story = archive / "story"
    index_path = archive / ".index.json"
    previous_index = _read_index(index_path)
    folded_versions = set(previous_index.folded_versions if previous_index else ())
    files = previous_index.files.copy() if previous_index else {}
    sources: dict[str, StorySource] = {}

    versions: dict[str, list[Path]] = defaultdict(list)
    for directory in gamedata_dir.iterdir():
        match = RES_VERSION_PATTERN.fullmatch(directory.name)
        if match and directory.is_dir(follow_symlinks=False):
            versions[match["timestamp"]].append(directory)

    for timestamp, directories in sorted(versions.items(), reverse=True):
        pending = {
            directory.name
            for directory in directories
            if directory.name not in folded_versions
            or directory.name == current_version
        }
        if not pending:
            continue

        scripts = _sources_at_timestamp(directories, folded_versions)
        for key, candidates in scripts.items():
            if not any(source.version in pending for source in candidates):
                continue
            previous = files.get(key)
            # Compare the inputs when available, including a fresh decode
            # of the indexed version. Fall back to the published copy only
            # when the original input for this key is gone.
            if (
                previous
                and previous.res_version[:17] == timestamp
                and all(source.version != previous.res_version for source in candidates)
            ):
                published = story / f"{key}.txt"
                if not published.is_file(follow_symlinks=False):
                    raise FileNotFoundError(
                        f"missing archived story script {key!r} from "
                        f"{previous.res_version} at {published}"
                    )
                candidates.append(StorySource(previous.res_version, published))
            source = _select_source(key, candidates)
            # The fixed-width timestamp occupies the first 17 characters.
            if previous and previous.res_version[:17] > timestamp:
                continue
            files[key] = StoryFile(res_version=source.version)
            sources[key] = source

    # Publish the index only after every changed script has been written.
    _publish_scripts(story, sources)
    index = StoryIndex(
        schema_version=2,
        folded_versions=sorted(folded_versions),
        files=dict(sorted(files.items())),
    )
    if index != previous_index:
        _write_index(index_path, index)
        logger.info(
            f"Story archive contains {len(files)} scripts from "
            f"{len(folded_versions)} resource versions"
        )


def _decoded_version(context: TaskContext) -> str | None:
    if gamedata.name in context.failed_tasks:
        raise UpstreamFailed(f"{gamedata.name} failed; story archive was not updated")
    # GameData may have been excluded when running StoryArchive on its own.
    version = context.client.version.res_version
    ready = context.client.config.gamedata_dir / version / ".gamedata-ready.json"
    return version if ready.is_file() else None


@task("StoryArchive", priority=1)
async def story_archive(
    res_version: Annotated[str | None, Depends(_decoded_version)], config: Config
) -> None:
    await anyio.to_thread.run_sync(
        update_story_archive, config.gamedata_dir, res_version
    )
