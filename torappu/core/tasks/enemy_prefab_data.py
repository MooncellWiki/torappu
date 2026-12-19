"""Movement and spawn-timing fields from enemy prefabs (``battle/prefabs/enemies/``).

These fields live on the prefab's Unity components rather than in gamedata
(checked against 2.7.81):

- ``Enemy._delayToBorn``: birth animation duration subtracted from spawn
  scheduling (``Scheduler._CreateEnemyItem``).
- ``Enemy._onlyDelayToBornOnTileStart``: skips the birth delay on
  ``tile_start`` / ``tile_flystart`` (``Enemy.get_delayToBorn``).
- ``MoveController._steeringFactor`` and ``MoveController._maxSteeringForce``:
  turning parameters (``MoveController._CalculateSteeringForce``).

Over 88% of enemy prefabs use the defaults
``(delayToBorn=0, onlyDelayToBornOnTileStart=False, steeringFactor=8,
maxSteeringForce=10)``, so ``prefabs.json`` only stores entries that differ
from those defaults.
"""

from math import isfinite
from pathlib import Path
from typing import Annotated

import UnityPy
from pydantic import BaseModel, TypeAdapter
from UnityPy.classes import GameObject

from torappu.core.client import Client
from torappu.core.di import Depends
from torappu.core.utils import unity as _unity  # noqa: F401
from torappu.core.utils.fs import replace_file, sync_directory
from torappu.core.utils.thread import run_sync

from .base import SkipTask, task
from .params import DiffSet, OutputDir

ENEMY_PREFAB_ASSET_PREFIX = "battle/prefabs/enemies/"
ENEMY_PREFAB_PREFIX = f"dyn/{ENEMY_PREFAB_ASSET_PREFIX}"
PREFABS_FILE = "prefabs.json"


class EnemyPrefab(BaseModel):
    delayToBorn: float
    onlyDelayToBornOnTileStart: bool
    steeringFactor: float
    maxSteeringForce: float


DEFAULT_PREFAB = EnemyPrefab(
    delayToBorn=0.0,
    onlyDelayToBornOnTileStart=False,
    steeringFactor=8.0,
    maxSteeringForce=10.0,
)

PrefabMap = TypeAdapter(dict[str, EnemyPrefab])


def _clean_float(value: object, field: str, container: str) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ValueError(f"invalid {field} value {value!r} in {container!r}")
    result = float(value)
    if not isfinite(result):
        raise ValueError(f"non-finite {field} value {value!r} in {container!r}")
    # Unity stores single-precision floats; round away binary32 representation noise.
    return round(result, 4)


def _clean_bool(value: object, field: str, container: str) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    raise ValueError(f"invalid {field} value {value!r} in {container!r}")


def extract_enemy_prefab(go: GameObject, container: str) -> EnemyPrefab:
    delay_to_born: float | None = None
    only_delay_on_start: bool | None = None
    steering_factor: float | None = None
    max_steering_force: float | None = None

    for comp_pptr in go.m_Components:
        if comp_pptr.type.name != "MonoBehaviour":
            continue
        tree = comp_pptr.deref().read_typetree()
        if not isinstance(tree, dict):
            continue

        if "_delayToBorn" in tree:
            if delay_to_born is not None:
                raise ValueError(f"duplicate Enemy component in {container!r}")
            if "_onlyDelayToBornOnTileStart" not in tree:
                raise ValueError(
                    f"missing _onlyDelayToBornOnTileStart in {container!r}"
                )
            delay_to_born = _clean_float(
                tree["_delayToBorn"], "_delayToBorn", container
            )
            only_delay_on_start = _clean_bool(
                tree["_onlyDelayToBornOnTileStart"],
                "_onlyDelayToBornOnTileStart",
                container,
            )

        if "_steeringFactor" in tree:
            if steering_factor is not None:
                raise ValueError(f"duplicate MoveController component in {container!r}")
            if "_maxSteeringForce" not in tree:
                raise ValueError(f"missing _maxSteeringForce in {container!r}")
            steering_factor = _clean_float(
                tree["_steeringFactor"], "_steeringFactor", container
            )
            max_steering_force = _clean_float(
                tree["_maxSteeringForce"], "_maxSteeringForce", container
            )

    if (
        delay_to_born is None
        or only_delay_on_start is None
        or steering_factor is None
        or max_steering_force is None
    ):
        raise ValueError(
            f"enemy prefab {container!r} is missing Enemy or MoveController fields"
        )

    return EnemyPrefab(
        delayToBorn=delay_to_born,
        onlyDelayToBornOnTileStart=only_delay_on_start,
        steeringFactor=steering_factor,
        maxSteeringForce=max_steering_force,
    )


def unpack_env(env: UnityPy.Environment) -> tuple[set[str], dict[str, EnemyPrefab]]:
    """Return ``(seen_keys, non_default_prefabs)`` for enemy prefabs in ``env``."""
    seen: set[str] = set()
    non_defaults: dict[str, EnemyPrefab] = {}

    for container, pptr in env.container.items():
        if not container.startswith(ENEMY_PREFAB_PREFIX) or not container.endswith(
            ".prefab"
        ):
            continue
        key = (
            container.removeprefix(ENEMY_PREFAB_PREFIX).removesuffix(".prefab").lower()
        )
        if key in seen:
            raise ValueError(f"enemy prefab {key!r} appears more than once")
        go = pptr.deref_parse_as_object()
        if not isinstance(go, GameObject):
            raise ValueError(f"enemy prefab {container!r} is not a GameObject")

        seen.add(key)
        prefab = extract_enemy_prefab(go, container)
        if prefab != DEFAULT_PREFAB:
            non_defaults[key] = prefab

    return seen, non_defaults


@run_sync
def unpack_bundles(
    bundle_paths: list[str],
) -> tuple[set[str], dict[str, EnemyPrefab]]:
    env = UnityPy.load(*bundle_paths)
    return unpack_env(env)


def merge_and_write(
    dest: Path,
    seen: set[str],
    non_defaults: dict[str, EnemyPrefab],
) -> None:
    """Merge incremental results into ``dest`` and publish atomically.

    Prefabs seen in the unpacked bundles whose values reverted to defaults are
    removed; prefabs from untouched bundles remain in place.
    """
    existing = PrefabMap.validate_json(dest.read_bytes()) if dest.is_file() else {}
    for key in seen:
        if key not in non_defaults:
            existing.pop(key, None)
    existing.update(non_defaults)
    payload = PrefabMap.dump_json(dict(sorted(existing.items())), indent=2) + b"\n"
    replace_file(dest, payload)
    sync_directory(dest.parent)


def _enemy_prefab_bundles(
    client: Client, output_dir: OutputDir, diff_set: DiffSet
) -> set[str]:
    all_bundles = {
        bundle
        for asset, bundle in client.asset_to_bundle.items()
        if asset.startswith(ENEMY_PREFAB_ASSET_PREFIX)
    }
    if not (output_dir / PREFABS_FILE).is_file():
        if not all_bundles:
            raise SkipTask(f"no bundle under {ENEMY_PREFAB_ASSET_PREFIX}")
        return all_bundles
    changed = all_bundles & diff_set
    if not changed:
        raise SkipTask(f"no changed bundle under {ENEMY_PREFAB_ASSET_PREFIX}")
    return changed


@task("EnemyPrefabData", priority=2, raw_subdir="enemy_prefab")
async def enemy_prefab_data(
    client: Client,
    output_dir: OutputDir,
    bundles: Annotated[set[str], Depends(_enemy_prefab_bundles)],
) -> None:
    paths = await client.fetch_asset_bundles(list(bundles))
    seen, non_defaults = await unpack_bundles([path for _, path in paths])
    output_dir.mkdir(parents=True, exist_ok=True)
    await run_sync(merge_and_write)(output_dir / PREFABS_FILE, seen, non_defaults)
