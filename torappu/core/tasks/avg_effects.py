"""Publish one named tar per AVG battle, background or image effect."""

import json
from dataclasses import dataclass
from hashlib import file_digest, sha256
from pathlib import Path
from typing import Annotated, TypedDict

import UnityPy

from torappu.core.client import Client
from torappu.core.di import Depends
from torappu.core.utils.fs import replace_file, sync_directory
from torappu.core.utils.thread import run_sync
from torappu.log import logger

from .avg_effect_archive import SCHEMA_VERSION, pack_effect
from .base import SkipTask, task
from .params import OutputDir

PREFIX = "avg/effects/"
CATEGORIES = {"battle", "background", "image"}


class EffectEntry(TypedDict):
    file: str
    source: str


@dataclass
class EffectPlan:
    builtins: Path
    bundles: list[str]
    changed: dict[str, str]
    entries: dict[str, EffectEntry]


def read_effect_index(output_dir: Path) -> dict[str, EffectEntry]:
    path = output_dir / "index.json"
    if not path.exists():
        return {}
    index = json.loads(path.read_bytes())
    if index["schemaVersion"] != SCHEMA_VERSION:
        return {}
    return index["effects"]


def _prefabs(client: Client) -> dict[str, str]:
    # Select manifest assets, not AB names: all battle prefabs live in
    # avg/fx/battle.*.ab. Nested animators/*.controller are dependencies.
    result = {}
    for asset, bundle in client.asset_to_bundle.items():
        if not asset.startswith(PREFIX):
            continue
        key = asset.removeprefix(PREFIX)
        category, _, name = key.partition("/")
        if category in CATEGORIES and name and "/" not in name:
            if "\\" in name or ":" in name:
                raise ValueError(f"Invalid AVG effect name {name!r}")
            result[key] = bundle
    return result


def _dependencies(client: Client, bundle: str) -> set[str]:
    pending = [bundle]
    seen = set()
    while pending:
        name = pending.pop()
        if name in seen:
            continue
        seen.add(name)
        pending.extend(client.bundle_dependencies[name])
    return seen


def _digest(path: Path) -> str:
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


async def _source_hashes(
    client: Client, dependencies: dict[str, set[str]], builtins: Path
) -> dict[str, str]:
    # The short signatures of anon/* always show up as changed in Client.diff().
    # Fingerprint those files directly. Other bundles have a full content MD5
    # in the hot update list, so unchanged ones need not be fetched at all.
    signatures: dict[str, str] = {}
    for name in sorted(set().union(*dependencies.values())):
        info = client.get_abinfo_by_path(name)
        if info.ignore_md5:
            path = await client.fetch_asset_bundle(name)
            signatures[name] = await run_sync(_digest)(Path(path))
        else:
            signatures[name] = info.md5

    builtin_hash = _digest(builtins)
    return {
        bundle: sha256(
            json.dumps(
                [bundle, builtin_hash, [(n, signatures[n]) for n in sorted(names)]]
            ).encode()
        ).hexdigest()
        for bundle, names in dependencies.items()
    }


def _publish(output_dir: Path, paths: list[str], plan: EffectPlan) -> None:
    entries = plan.entries
    changed = plan.changed
    output_dir.mkdir(parents=True, exist_ok=True)
    if changed:
        env = UnityPy.load(str(plan.builtins), *paths)
        containers = env.container
        updated_dirs = set()
        for key, bundle in changed.items():
            container = f"dyn/{PREFIX}{key}.prefab"
            try:
                root = containers[container].deref()
            except KeyError as exc:
                raise ValueError(f"Missing {container!r} in {bundle!r}") from exc
            data = pack_effect(key, root)
            target = output_dir / entries[key]["file"]
            if not target.is_file() or target.read_bytes() != data:
                target.parent.mkdir(exist_ok=True)
                replace_file(target, data)
                updated_dirs.add(target.parent)
        for directory in updated_dirs:
            sync_directory(directory)
        sync_directory(output_dir)

    # Each named archive is replaced atomically. Publish the index last.
    index = {"schemaVersion": SCHEMA_VERSION, "effects": dict(sorted(entries.items()))}
    replace_file(
        output_dir / "index.json", json.dumps(index, ensure_ascii=False).encode()
    )
    sync_directory(output_dir)
    logger.info(f"AvgEffects: exported {len(changed)} of {len(entries)} prefabs")


async def _plan(client: Client, output_dir: OutputDir) -> EffectPlan:
    prefabs = _prefabs(client)
    bundles = set(prefabs.values())
    if client.bundle_dependencies:
        dependencies = {name: _dependencies(client, name) for name in bundles}
    else:
        # Older torappu_index versions have no dependency table. Load the
        # shared files used by Avg plus the common shader bundle.
        shared = {
            name
            for name in client.ab_infos
            if name.startswith(("anon/", "refs/", "[uc]shaders"))
        }
        dependencies = {name: {name, *shared} for name in bundles}

    builtins = client.config.assets_dir / "avg" / "unity default resources"
    sources = await _source_hashes(client, dependencies, builtins)
    previous = read_effect_index(output_dir) if client.prev_version else {}
    entries: dict[str, EffectEntry] = {}
    changed: dict[str, str] = {}
    for key, bundle in sorted(prefabs.items()):
        filename = f"{key}.avgfx.tar"
        entries[key] = {"file": filename, "source": sources[bundle]}
        if previous.get(key) != entries[key] or not (output_dir / filename).is_file():
            changed[key] = bundle

    if not changed and previous == entries and previous:
        raise SkipTask("no AVG effect inputs changed")
    needed = set().union(*(dependencies[b] for b in set(changed.values())))
    return EffectPlan(builtins, sorted(needed), changed, entries)


@task("AvgEffects", priority=3, raw_subdir="avg/effects")
async def avg_effects(
    client: Client, output_dir: OutputDir, plan: Annotated[EffectPlan, Depends(_plan)]
) -> None:
    paths = [path for _, path in await client.fetch_asset_bundles(plan.bundles)]
    await run_sync(_publish)(output_dir, paths, plan)
