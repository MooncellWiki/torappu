"""Fold decoded story scripts into the cumulative archive and its index."""

from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from typing import Annotated, Literal
from uuid import uuid4

from filelock import FileLock
from pydantic import BaseModel, Field

from torappu.core.utils.path import RES_VERSION_PATTERN
from torappu.log import logger

type ResourceVersion = Annotated[str, Field(pattern=RES_VERSION_PATTERN)]


class StoryFile(BaseModel):
    res_version: ResourceVersion
    sha256: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    size: Annotated[int, Field(ge=0)]


class StoryIndex(BaseModel):
    schema_version: Literal[1]
    folded_versions: list[ResourceVersion]
    files: dict[str, StoryFile]


@dataclass(frozen=True, slots=True)
class StorySource:
    version: str
    path: Path

    def record(self, content: bytes) -> StoryFile:
        return StoryFile(
            res_version=self.version,
            sha256=sha256(content).hexdigest(),
            size=len(content),
        )


def _read_index(path: Path) -> StoryIndex | None:
    if not path.exists(follow_symlinks=False):
        return None
    if not path.is_file(follow_symlinks=False):
        raise ValueError(f"expected a regular story archive index at {path}")
    try:
        return StoryIndex.model_validate_json(path.read_bytes())
    except ValueError as exc:
        raise ValueError(f"invalid story archive index {path}: {exc}") from exc


def _write_atomic(path: Path, content: bytes) -> None:
    # Use the normal output umask so the service reading the shared volume can
    # serve these files. The temporary file is on the same filesystem as path.
    temporary = path.with_name(f".{uuid4().hex}.tmp")
    output = temporary.open("xb")
    try:
        with output:
            output.write(content)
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


def _candidates_at_timestamp(
    versions: list[Path], folded_versions: set[str]
) -> dict[str, StorySource]:
    candidates: dict[str, StorySource] = {}
    # The timestamps are equal; use the greatest name for provenance only
    # after checking that overlapping scripts have identical bytes.
    for version_dir in sorted(
        versions, key=lambda directory: directory.name, reverse=True
    ):
        for key, path in _scripts(version_dir):
            previous = candidates.setdefault(key, StorySource(version_dir.name, path))
            if (
                previous.path != path
                and previous.path.read_bytes() != path.read_bytes()
            ):
                raise ValueError(
                    f"conflicting story script {key!r} at the same resource timestamp: "
                    f"{previous.path} and {path}"
                )
            folded_versions.add(version_dir.name)
    return candidates


def _ensure_directory(path: Path) -> None:
    path.mkdir(exist_ok=True)
    if not path.is_dir(follow_symlinks=False):
        raise ValueError(f"expected a real story archive directory at {path}")


def _publish_scripts(
    story: Path, sources: dict[str, StorySource], files: dict[str, StoryFile]
) -> None:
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
        record = source.record(content)
        expected = files[key]
        if (record.sha256, record.size) != (expected.sha256, expected.size):
            raise ValueError(
                f"story script changed during archive update: {source.path}"
            )
        if target.is_file(follow_symlinks=False) and target.read_bytes() == content:
            continue
        _write_atomic(target, content)


def update_story_archive(
    gamedata_dir: Path, current_version: str | None = None
) -> None:
    """Fold new version directories and revisit the just-decoded version, if any.

    Existing snapshots with scripts are eligible without a readiness marker.
    Their files are expected to be stable once folded. The current version is
    rescanned so a successful decode can add files to a partial historical input.
    """
    archive = gamedata_dir / "all"
    _ensure_directory(archive)
    index_path = archive / ".index.json"
    with FileLock(gamedata_dir / ".story-archive.lock"):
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
            if all(
                directory.name in folded_versions and directory.name != current_version
                for directory in directories
            ):
                continue

            candidates = _candidates_at_timestamp(directories, folded_versions)
            for key, source in candidates.items():
                previous = files.get(key)
                # The fixed-width timestamp occupies the first 17 characters.
                if previous and previous.res_version[:17] > timestamp:
                    continue
                record = source.record(source.path.read_bytes())
                if previous and previous.res_version[:17] == timestamp:
                    if (previous.sha256, previous.size) != (record.sha256, record.size):
                        raise ValueError(
                            f"conflicting story script {key!r} at the same resource "
                            f"timestamp: indexed from {previous.res_version}, "
                            f"found different bytes in {source.path}"
                        )
                    if previous.res_version > record.res_version:
                        record = previous
                files[key] = record
                sources[key] = source

        # Publish scripts first. If interrupted, the previous index stays in
        # place and the next run rescans the uncommitted versions.
        _publish_scripts(archive / "story", sources, files)
        index = StoryIndex(
            schema_version=1,
            folded_versions=sorted(folded_versions),
            files=dict(sorted(files.items())),
        )
        if index != previous_index:
            _write_atomic(index_path, (index.model_dump_json(indent=2) + "\n").encode())
            logger.info(
                f"Story archive contains {len(files)} scripts from "
                f"{len(folded_versions)} resource versions"
            )
