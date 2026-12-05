"""Fold decoded story scripts into the cumulative archive and its index."""

import os
import sys
from collections import defaultdict
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Literal
from uuid import uuid4

from pydantic import BaseModel, Field

from torappu.config import Config
from torappu.core.di import Depends
from torappu.core.utils.path import RES_VERSION_PATTERN
from torappu.core.utils.thread import run_sync
from torappu.log import logger

from .base import TaskContext, UpstreamFailed, task
from .gamedata import DECODING_MARKER, READY_MARKER, gamedata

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


def _timestamp(version: str) -> str:
    match = RES_VERSION_PATTERN.fullmatch(version)
    if match is None:
        raise ValueError(f"invalid resource version {version!r}")
    return match["timestamp"]


def _sync_directory(path: Path) -> None:
    # Make created or renamed entries durable. Windows cannot open a directory.
    if sys.platform == "win32":
        return
    descriptor = os.open(path, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _replace_file(path: Path, content: bytes) -> None:
    """Replace ``path`` so readers see either the old or the new file.

    The caller syncs ``path.parent`` to make the rename durable.
    """
    # Use the normal output umask so the service reading the shared volume can
    # serve these files. The temporary file is on the same filesystem as path.
    temporary = path.with_name(f".{uuid4().hex}.tmp")
    output = temporary.open("xb")
    try:
        with output:
            output.write(content)
            # Scripts must be on disk before the index that lists them, or a
            # crash can leave the index ahead of the scripts.
            output.flush()
            os.fsync(output.fileno())
        # A rename replaces a symbolic or hard link instead of writing
        # through it, so the other names keep their contents.
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def _write_index(path: Path, index: StoryIndex) -> None:
    _replace_file(path, (index.model_dump_json(indent=2) + "\n").encode())
    _sync_directory(path.parent)


@contextmanager
def _exclusive_lock(path: Path) -> Iterator[None]:
    """Hold an exclusive lock on ``path`` while the block runs."""
    with path.open("ab") as lock:
        if sys.platform == "win32":
            import msvcrt

            lock.seek(0)
            # Retries for about ten seconds, then raises.
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
            try:
                yield
            finally:
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            # Closing the file releases the lock, also when the process dies,
            # so a crash never leaves a stale lock behind.
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            yield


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


def _ensure_directory(path: Path) -> bool:
    """Create ``path`` if it is missing and return whether it was created."""
    created = not path.exists(follow_symlinks=False)
    path.mkdir(exist_ok=True)
    if not path.is_dir(follow_symlinks=False):
        raise ValueError(f"expected a real story archive directory at {path}")
    return created


def _is_own_file(path: Path) -> bool:
    # Neither a symbolic link nor one of several names for the same file.
    return path.is_file(follow_symlinks=False) and path.stat().st_nlink == 1


def _publish_scripts(story: Path, sources: dict[str, StorySource]) -> None:
    # Directories whose entries change, synced before the index is replaced.
    changed = {story.parent} if _ensure_directory(story) else set()
    directories = {story}
    for key, source in sorted(sources.items()):
        relative = Path(f"{key}.txt")
        directory = story
        for part in relative.parent.parts:
            parent, directory = directory, directory / part
            if directory not in directories:
                if _ensure_directory(directory):
                    changed.add(parent)
                directories.add(directory)

        target = directory / relative.name
        content = source.path.read_bytes()
        # A symbolic or hard link may share its bytes with a version
        # directory, which GameData rewrites in place. Give the archive its
        # own file even when the bytes currently match.
        if (
            _is_own_file(target)
            and target.stat().st_size == len(content)
            and target.read_bytes() == content
        ):
            continue
        _replace_file(target, content)
        changed.add(directory)

    for directory in changed:
        _sync_directory(directory)


def update_story_archive(
    gamedata_dir: Path, current_version: str | None = None
) -> None:
    """Fold new version directories and revisit the just-decoded version, if any.

    Existing snapshots with scripts are eligible without a readiness marker.
    A directory GameData is decoding, or failed to finish, is skipped.
    The just-decoded version can add missing scripts and repair its previously
    published bytes. A newer version that supplied the same path still wins.
    """
    # Without the lock, overlapping runs can publish the scripts of one run
    # under the index of the other.
    with _exclusive_lock(gamedata_dir / ".story-archive.lock"):
        _fold_versions(gamedata_dir, current_version)


def _fold_versions(gamedata_dir: Path, current_version: str | None) -> None:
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
        if not match or not directory.is_dir(follow_symlinks=False):
            continue
        if (directory / DECODING_MARKER).exists():
            logger.warning(
                f"Skipping story scripts of {directory.name}: its GameData decode "
                "is running or was interrupted"
            )
            continue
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
        # A finished decode without scripts has nothing left to fold.
        folded_versions.update(
            name for name in pending if (gamedata_dir / name / READY_MARKER).is_file()
        )
        for key, candidates in scripts.items():
            if not any(source.version in pending for source in candidates):
                continue
            previous = files.get(key)
            previous_timestamp = _timestamp(previous.res_version) if previous else None
            # A newer timestamp supplies this path, so these inputs are never
            # published and need not agree with each other.
            if previous_timestamp is not None and previous_timestamp > timestamp:
                continue
            # Compare the inputs when available, including a fresh decode
            # of the indexed version. Fall back to the published copy only
            # when the original input for this key is gone.
            if (
                previous
                and previous_timestamp == timestamp
                and all(source.version != previous.res_version for source in candidates)
            ):
                published = story / f"{key}.txt"
                if published.is_file(follow_symlinks=False):
                    candidates.append(StorySource(previous.res_version, published))
                else:
                    # Neither copy of the indexed bytes is left to compare
                    # with, so the remaining inputs restore the script.
                    logger.warning(
                        f"Archived story script {key!r} from {previous.res_version} "
                        f"is missing at {published} and its input is gone; "
                        "restoring it from "
                        + ", ".join(sorted(source.version for source in candidates))
                    )
            source = _select_source(key, candidates)
            files[key] = StoryFile(res_version=source.version)
            sources[key] = source

    # Publish the index only after every changed script is on disk.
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
    ready = context.client.config.gamedata_dir / version / READY_MARKER
    return version if ready.is_file() else None


@task("StoryArchive", priority=1)
async def story_archive(
    res_version: Annotated[str | None, Depends(_decoded_version)], config: Config
) -> None:
    await run_sync(update_story_archive)(config.gamedata_dir, res_version)
