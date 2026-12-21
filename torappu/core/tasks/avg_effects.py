"""Publish one named tar per AVG battle, background or image effect."""

from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Annotated

import UnityPy

from torappu.core.client import Client
from torappu.core.di import Depends
from torappu.core.utils.fs import replace_file, sync_directory
from torappu.core.utils.thread import run_sync
from torappu.log import logger

from .avg_effect_archive import pack_effect
from .base import SkipTask, task
from .params import DiffSet, OutputDir

PREFIX = "avg/effects/"
CATEGORIES = {"battle", "background", "image"}


@dataclass
class EffectPlan:
    builtins: Path
    bundles: list[str]
    changed: dict[str, str]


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


def _effect_diff(client: Client, diff_set: DiffSet) -> set[str]:
    # Client.diff() always flags short signatures. Use the bundle cache's
    # name, short signature and size check for shared anon dependencies.
    previous = client.prev_hot_update_list
    if previous is None:
        return diff_set
    return diff_set - {
        old.name
        for old in previous.ab_infos
        if old.ignore_md5
        and (current := client.ab_infos.get(old.name)) is not None
        and current.ignore_md5
        and current.md5 == old.md5
        and current.ab_size == old.ab_size
    }


def _plan(client: Client, output_dir: OutputDir, diff_set: DiffSet) -> EffectPlan:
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

    diff = _effect_diff(client, diff_set)
    changed = {
        key: bundle
        for key, bundle in sorted(prefabs.items())
        if not dependencies[bundle].isdisjoint(diff)
        or not (output_dir / f"{key}.avgfx.tar").is_file()
    }
    if not changed:
        raise SkipTask("no AVG effect inputs changed")
    needed = set().union(*(dependencies[b] for b in set(changed.values())))
    builtins = client.config.assets_dir / "avg" / "unity default resources"
    return EffectPlan(builtins, sorted(needed), changed)


def _publish(output_dir: Path, paths: list[str], plan: EffectPlan) -> None:
    env = UnityPy.load(str(plan.builtins), *paths)
    containers = env.container
    output_dir.mkdir(parents=True, exist_ok=True)
    # Finish packing before replacing any live archive. A bad prefab must
    # leave the previous version usable even when the next AB diff is empty.
    with TemporaryDirectory(dir=output_dir, prefix=".avgfx-") as staging:
        pending: dict[Path, Path] = {}
        for key, bundle in plan.changed.items():
            container = f"dyn/{PREFIX}{key}.prefab"
            try:
                root = containers[container].deref()
            except KeyError as exc:
                raise ValueError(f"Missing {container!r} in {bundle!r}") from exc
            data = pack_effect(key, root)
            target = output_dir / f"{key}.avgfx.tar"
            if target.is_file() and target.read_bytes() == data:
                continue
            staged = Path(staging) / str(len(pending))
            replace_file(staged, data)
            pending[target] = staged

        for target, staged in pending.items():
            target.parent.mkdir(exist_ok=True)
            staged.replace(target)
        for directory in {target.parent for target in pending}:
            sync_directory(directory)
    sync_directory(output_dir)
    logger.info(f"AvgEffects: updated {len(pending)} of {len(plan.changed)} prefabs")


@task("AvgEffects", priority=3, raw_subdir="avg/effects")
async def avg_effects(
    client: Client, output_dir: OutputDir, plan: Annotated[EffectPlan, Depends(_plan)]
) -> None:
    paths = [path for _, path in await client.fetch_asset_bundles(plan.bundles)]
    await run_sync(_publish)(output_dir, paths, plan)
