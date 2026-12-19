"""Shared cumulative archive logic for gamedata subtrees (story scripts, levels)."""

import sys
from collections import defaultdict
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, Field

from torappu.core.di import Depends
from torappu.core.utils.fs import replace_file, sync_directory
from torappu.core.utils.path import RES_VERSION_PATTERN
from torappu.log import logger

from .base import TaskContext, UpstreamFailed
from .gamedata import DECODING_MARKER, READY_MARKER, gamedata

type ResourceVersion = Annotated[str, Field(pattern=RES_VERSION_PATTERN)]


class ArchivedFile(BaseModel):
    res_version: ResourceVersion


class ArchiveIndex(BaseModel):
    # Version 1 (StoryArchive) also stored a digest and byte count in each file record.
    schema_version: Literal[1, 2]
    folded_versions: list[ResourceVersion]
    files: dict[str, ArchivedFile]


@dataclass(frozen=True, slots=True)
class ArchiveSource:
    version: str
    path: Path


@dataclass(frozen=True, slots=True)
class ArchiveSpec:
    """Configuration for a cumulative ``gamedata/all/<subdir>/`` archive."""

    label: str
    """Lowercase noun for logs/errors, e.g. ``'story'`` or ``'level'``."""
    item_singular: str
    """Singular item phrase for logs/errors, e.g. ``'story script'``."""
    item_plural: str
    """Plural item phrase for logs/errors, e.g. ``'story scripts'``."""
    subdir: str
    """Subdirectory under ``gamedata/all/``, e.g. ``'story'`` or ``'levels'``."""
    suffix: str
    """Lowercase file extension including dot, e.g. ``'.txt'`` or ``'.json'``."""
    index_name: str
    """Index filename under ``gamedata/all/``."""
    lock_name: str
    """Lock filename under ``gamedata/``."""
    collect: Callable[[Path], Iterator[tuple[str, Path]]]
    """Yield ``(lowercase_key_without_suffix, path)`` for one version directory."""


def raise_walk_error(error: OSError) -> None:
    raise error


def _read_index(path: Path, spec: ArchiveSpec) -> ArchiveIndex | None:
    if not path.exists(follow_symlinks=False):
        return None
    if not path.is_file(follow_symlinks=False):
        raise ValueError(f"expected a regular {spec.label} archive index at {path}")
    try:
        return ArchiveIndex.model_validate_json(path.read_bytes())
    except ValueError as exc:
        raise ValueError(f"invalid {spec.label} archive index {path}: {exc}") from exc


def _timestamp(version: str) -> str:
    match = RES_VERSION_PATTERN.fullmatch(version)
    if match is None:
        raise ValueError(f"invalid resource version {version!r}")
    return match["timestamp"]


def _write_index(path: Path, index: ArchiveIndex) -> None:
    replace_file(path, (index.model_dump_json(indent=2) + "\n").encode())
    sync_directory(path.parent)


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


def _sources_at_timestamp(
    versions: list[Path],
    folded_versions: set[str],
    spec: ArchiveSpec,
) -> dict[str, list[ArchiveSource]]:
    sources: dict[str, list[ArchiveSource]] = defaultdict(list)
    for version_dir in versions:
        for key, path in spec.collect(version_dir):
            sources[key].append(ArchiveSource(version_dir.name, path))
            folded_versions.add(version_dir.name)
    return sources


def _select_source(
    key: str, sources: list[ArchiveSource], spec: ArchiveSpec
) -> ArchiveSource:
    if len(sources) == 1:
        return sources[0]
    # The timestamps are equal. Use the greatest version name for provenance
    # only after verifying that all sources agree on the bytes.
    winner = max(sources, key=lambda source: source.version)
    content = winner.path.read_bytes()
    for source in sources:
        if source != winner and source.path.read_bytes() != content:
            raise ValueError(
                f"conflicting {spec.item_singular} {key!r} at the same resource "
                f"timestamp: {winner.version} ({winner.path}) and "
                f"{source.version} ({source.path})"
            )
    return winner


def _ensure_directory(path: Path, spec: ArchiveSpec) -> bool:
    """Create ``path`` if it is missing and return whether it was created."""
    created = not path.exists(follow_symlinks=False)
    path.mkdir(exist_ok=True)
    if not path.is_dir(follow_symlinks=False):
        raise ValueError(f"expected a real {spec.label} archive directory at {path}")
    return created


def _is_own_file(path: Path) -> bool:
    # Neither a symbolic link nor one of several names for the same file.
    return path.is_file(follow_symlinks=False) and path.stat().st_nlink == 1


def _publish_files(
    target_root: Path, sources: dict[str, ArchiveSource], spec: ArchiveSpec
) -> None:
    # Directories whose entries change, synced before the index is replaced.
    changed = {target_root.parent} if _ensure_directory(target_root, spec) else set()
    directories = {target_root}
    for key, source in sorted(sources.items()):
        relative = Path(f"{key}{spec.suffix}")
        directory = target_root
        for part in relative.parent.parts:
            parent, directory = directory, directory / part
            if directory not in directories:
                if _ensure_directory(directory, spec):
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
        replace_file(target, content)
        changed.add(directory)

    for directory in changed:
        sync_directory(directory)


def update_gamedata_archive(
    gamedata_dir: Path,
    spec: ArchiveSpec,
    current_version: str | None = None,
) -> None:
    """Fold new version directories and revisit the just-decoded version, if any.

    Existing snapshots with matching files are eligible without a readiness
    marker. A directory GameData is decoding, or failed to finish, is skipped.
    The just-decoded version can add missing files and repair its previously
    published bytes. A newer version that supplied the same path still wins.
    """
    # Without the lock, overlapping runs can publish the files of one run
    # under the index of the other.
    with _exclusive_lock(gamedata_dir / spec.lock_name):
        _fold_versions(gamedata_dir, spec, current_version)


def _fold_versions(
    gamedata_dir: Path, spec: ArchiveSpec, current_version: str | None
) -> None:
    archive = gamedata_dir / "all"
    _ensure_directory(archive, spec)
    target_root = archive / spec.subdir
    index_path = archive / spec.index_name
    previous_index = _read_index(index_path, spec)
    folded_versions = set(previous_index.folded_versions if previous_index else ())
    files = previous_index.files.copy() if previous_index else {}
    sources: dict[str, ArchiveSource] = {}

    versions: dict[str, list[Path]] = defaultdict(list)
    for directory in gamedata_dir.iterdir():
        match = RES_VERSION_PATTERN.fullmatch(directory.name)
        if not match or not directory.is_dir(follow_symlinks=False):
            continue
        if (directory / DECODING_MARKER).exists():
            logger.warning(
                f"Skipping {spec.item_plural} of {directory.name}: its GameData "
                "decode is running or was interrupted"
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

        collected = _sources_at_timestamp(directories, folded_versions, spec)
        # A finished decode without matching files has nothing left to fold.
        folded_versions.update(
            name for name in pending if (gamedata_dir / name / READY_MARKER).is_file()
        )
        for key, candidates in collected.items():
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
                published = target_root / f"{key}{spec.suffix}"
                if published.is_file(follow_symlinks=False):
                    candidates.append(ArchiveSource(previous.res_version, published))
                else:
                    # Neither copy of the indexed bytes is left to compare
                    # with, so the remaining inputs restore the file.
                    logger.warning(
                        f"Archived {spec.item_singular} {key!r} from "
                        f"{previous.res_version} is missing at {published} and "
                        "its input is gone; restoring it from "
                        + ", ".join(sorted(source.version for source in candidates))
                    )
            source = _select_source(key, candidates, spec)
            files[key] = ArchivedFile(res_version=source.version)
            sources[key] = source

    # Publish the index only after every changed file is on disk.
    _publish_files(target_root, sources, spec)
    index = ArchiveIndex(
        schema_version=2,
        folded_versions=sorted(folded_versions),
        files=dict(sorted(files.items())),
    )
    if index != previous_index:
        _write_index(index_path, index)
        logger.info(
            f"{spec.label.capitalize()} archive contains {len(files)} "
            f"{spec.item_plural} from {len(folded_versions)} resource versions"
        )


def decoded_version(label: str) -> Depends:
    """Resolve the current resource version when ready, or skip if GameData failed."""

    def dependency(context: TaskContext) -> str | None:
        if gamedata.name in context.failed_tasks:
            raise UpstreamFailed(
                f"{gamedata.name} failed; {label} archive was not updated"
            )
        # GameData may have been excluded when running the archive task on its own.
        version = context.client.version.res_version
        ready = context.client.config.gamedata_dir / version / READY_MARKER
        return version if ready.is_file() else None

    return Depends(dependency)
