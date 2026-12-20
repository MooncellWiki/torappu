"""Extract stage trap/token metadata into a compact JSON for frontend consumers.

Combines three native game sources into ``assets/trap_info/traps.json`` so
frontend widgets do not hard-code trap ID lists:

- ``arts/charavatars/`` manifest entries (filtered to keys present in
  ``excel/character_table.json``): whether ``assets/char_avatar/<id>.png``
  exists (``CharacterUtil.LoadCharAvatar``).
- ``battle/prefabs/[uc]tokens/`` prefabs: whether the ``Token`` rewrites tile
  options in a way that affects pathfinding or terrain height
  (``Tile.RefreshTileOptionsViaToken`` / ``Token.get_rewriteTileOptions`` /
  ``Token.get_tileOptions``: ``overrideObstacleLikeMoveCost``, clearing the
  walk bit of ``passableMask``, or ``_rewriteTileHeightType``).
- ``excel/roguelike_topic_table.json`` ``details[*].gameConst``: roguelike
  chest/box roles (``goldChestTrapId``, ``normBoxTrapId``, ``rareBoxTrapId``,
  ``badBoxTrapId``, ``toolBoxTrapId`` — ``RoguelikeBattleUtil.CheckIsGoldTrap``
  / ``CheckIsRogue2GoldTrap``).

Entries from earlier versions are preserved on merge so retired archived levels
keep their trap metadata even if a key leaves future tables.
"""

from pathlib import Path
from typing import Annotated, Any, Literal

import UnityPy
from pydantic import BaseModel, TypeAdapter
from UnityPy.classes import GameObject

from torappu.core.client import Client
from torappu.core.di import Depends
from torappu.core.utils import unity as _unity  # noqa: F401
from torappu.core.utils.fs import replace_file, sync_directory
from torappu.core.utils.thread import run_sync

from .base import task
from .params import DiffSet, OutputDir, gamedata

AVATAR_ASSET_PREFIX = "arts/charavatars/"
TOKEN_PREFAB_ASSET_PREFIX = "battle/prefabs/[uc]tokens/"
TOKEN_PREFAB_PREFIX = f"dyn/{TOKEN_PREFAB_ASSET_PREFIX}"
TRAPS_FILE = "traps.json"

BoxKind = Literal["gold", "norm", "rare", "bad", "tool"]

ROGUELIKE_BOX_FIELDS: tuple[tuple[str, BoxKind], ...] = (
    ("goldChestTrapId", "gold"),
    ("normBoxTrapId", "norm"),
    ("rareBoxTrapId", "rare"),
    ("badBoxTrapId", "bad"),
    ("toolBoxTrapId", "tool"),
)


class TrapInfoEntry(BaseModel):
    avatar: bool = False
    affectsPath: bool = False
    box: BoxKind | None = None


DEFAULT_ENTRY = TrapInfoEntry()
TrapInfoMap = TypeAdapter(dict[str, TrapInfoEntry])


def _clean_bool(value: object, field: str, container: str) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    raise ValueError(f"invalid {field} value {value!r} in {container!r}")


def _clean_int(value: object, field: str, container: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"invalid {field} value {value!r} in {container!r}")
    return value


def _resolve_token_modes(
    root_tree: dict[str, Any], assets_file: Any, container: str
) -> list[dict[str, Any]]:
    raw_modes = root_tree.get("_modes")
    if not isinstance(raw_modes, list):
        raise ValueError(f"token prefab {container!r} is missing _modes list")

    modes: list[dict[str, Any]] = []
    seen_pids: set[int] = set()
    for index, raw_ref in enumerate(raw_modes):
        if not isinstance(raw_ref, dict):
            raise ValueError(
                f"invalid _modes[{index}] entry {raw_ref!r} in {container!r}"
            )
        pid = raw_ref.get("m_PathID")
        file_id = raw_ref.get("m_FileID", 0)
        if not isinstance(pid, int) or not isinstance(file_id, int):
            raise ValueError(
                f"invalid _modes[{index}] PPtr {raw_ref!r} in {container!r}"
            )
        if pid == 0 or pid in seen_pids:
            continue
        if file_id != 0:
            raise ValueError(
                f"external _modes[{index}] PPtr {raw_ref!r} in {container!r}"
            )
        seen_pids.add(pid)
        reader = assets_file.objects.get(pid)
        if reader is None:
            raise ValueError(
                f"dangling _modes[{index}] m_PathID={pid} in {container!r}"
            )
        mode_tree = reader.read_typetree()
        if not isinstance(mode_tree, dict):
            raise ValueError(
                f"_modes[{index}] m_PathID={pid} is not a MonoBehaviour "
                f"in {container!r}"
            )
        modes.append(mode_tree)
    return modes


def _mode_affects_path(tree: dict[str, Any], container: str) -> bool:
    tile_options = tree.get("_tileOptions")
    if not isinstance(tile_options, dict):
        raise ValueError(f"missing _tileOptions dict in {container!r}")
    for field in ("overrideObstacleLikeMoveCost", "passableMask"):
        if field not in tile_options:
            raise ValueError(f"missing _tileOptions.{field} in {container!r}")
    for field in ("_keepCurrentPassableMask", "_rewriteTileHeightType"):
        if field not in tree:
            raise ValueError(f"missing {field} in {container!r}")

    override_obstacle = _clean_bool(
        tile_options["overrideObstacleLikeMoveCost"],
        "_tileOptions.overrideObstacleLikeMoveCost",
        container,
    )
    keep_passable = _clean_bool(
        tree["_keepCurrentPassableMask"],
        "_keepCurrentPassableMask",
        container,
    )
    passable_mask = _clean_int(
        tile_options["passableMask"],
        "_tileOptions.passableMask",
        container,
    )
    rewrite_height = _clean_bool(
        tree["_rewriteTileHeightType"],
        "_rewriteTileHeightType",
        container,
    )
    return (
        override_obstacle
        or (not keep_passable and (passable_mask & 1) == 0)
        or rewrite_height
    )


def extract_token_affects_path(go: GameObject, container: str) -> bool:
    """Return True if ``go`` is a Token whose tile rewrite affects path/height."""
    root_tree: dict[str, Any] | None = None
    root_assets_file: Any = None
    for comp_pptr in go.m_Components:
        if comp_pptr.type.name != "MonoBehaviour":
            continue
        reader = comp_pptr.deref()
        tree = reader.read_typetree()
        if isinstance(tree, dict) and "_rewriteTileOptions" in tree:
            if root_tree is not None:
                raise ValueError(f"duplicate Token component in {container!r}")
            root_tree = tree
            root_assets_file = reader.assets_file

    # Character-based summons under [uc]tokens/ are not Token subclasses and
    # cannot rewrite tile options.
    if root_tree is None:
        return False

    rewrite = _clean_bool(
        root_tree["_rewriteTileOptions"], "_rewriteTileOptions", container
    )
    if not rewrite:
        return False

    modes = _resolve_token_modes(root_tree, root_assets_file, container)
    if not modes:
        raise ValueError(
            f"token prefab {container!r} sets _rewriteTileOptions without TokenMode"
        )
    # Evaluate every referenced mode so schema anomalies in later modes are not hidden.
    results = [_mode_affects_path(mode, container) for mode in modes]
    return any(results)


def unpack_env(env: UnityPy.Environment) -> tuple[set[str], set[str]]:
    """Return ``(seen_keys, path_affecting_keys)`` for token prefabs in ``env``."""
    seen: set[str] = set()
    affects_path: set[str] = set()

    for container, pptr in env.container.items():
        if not container.startswith(TOKEN_PREFAB_PREFIX) or not container.endswith(
            ".prefab"
        ):
            continue
        key = (
            container.removeprefix(TOKEN_PREFAB_PREFIX).removesuffix(".prefab").lower()
        )
        if key in seen:
            raise ValueError(f"token prefab {key!r} appears more than once")
        go = pptr.deref_parse_as_object()
        if not isinstance(go, GameObject):
            raise ValueError(f"token prefab {container!r} is not a GameObject")

        seen.add(key)
        if extract_token_affects_path(go, container):
            affects_path.add(key)

    return seen, affects_path


@run_sync
def unpack_bundles(bundle_paths: list[str]) -> tuple[set[str], set[str]]:
    if not bundle_paths:
        return set(), set()
    env = UnityPy.load(*bundle_paths)
    return unpack_env(env)


def extract_avatars(
    asset_to_bundle: dict[str, str],
    character_keys: set[str],
) -> set[str]:
    """Return ``character_table`` keys that have an ``arts/charavatars/`` asset.

    ``CharAvatar`` flattens nested textures such as ``arts/charavatars/elite/``
    by ``Texture2D.m_Name``, so match on the asset basename.
    """
    avatars: set[str] = set()
    for asset in asset_to_bundle:
        if not asset.startswith(AVATAR_ASSET_PREFIX):
            continue
        key = asset.rsplit("/", 1)[-1]
        if key in character_keys:
            avatars.add(key)
    return avatars


def extract_roguelike_boxes(roguelike_table: dict[str, Any]) -> dict[str, BoxKind]:
    """Return ``trap_id -> box_kind`` from ``roguelike_topic_table.details``."""
    details = roguelike_table.get("details")
    if not isinstance(details, dict):
        raise ValueError("roguelike_topic_table.json is missing a details mapping")

    boxes: dict[str, BoxKind] = {}
    for topic_id, detail in details.items():
        if not isinstance(detail, dict):
            raise ValueError(f"invalid roguelike detail for {topic_id!r}")
        game_const = detail.get("gameConst")
        if not isinstance(game_const, dict):
            raise ValueError(f"roguelike topic {topic_id!r} is missing gameConst")
        for field, kind in ROGUELIKE_BOX_FIELDS:
            raw_id = game_const.get(field)
            if raw_id is None or raw_id == "":
                continue
            if not isinstance(raw_id, str):
                raise ValueError(
                    f"invalid {field} value {raw_id!r} in roguelike topic {topic_id!r}"
                )
            prev = boxes.get(raw_id)
            if prev is not None and prev != kind:
                raise ValueError(
                    f"conflicting roguelike box kinds for {raw_id!r}: {prev} vs {kind}"
                )
            boxes[raw_id] = kind
    return boxes


def merge_and_write(
    dest: Path,
    character_keys: set[str],
    avatars: set[str],
    boxes: dict[str, BoxKind],
    current_prefab_keys: set[str],
    seen_prefabs: set[str],
    path_affecting: set[str],
) -> None:
    """Merge incremental trap metadata into ``dest`` and publish atomically."""
    existing = TrapInfoMap.validate_json(dest.read_bytes()) if dest.is_file() else {}
    all_keys = set(existing) | character_keys | seen_prefabs | set(boxes)

    merged: dict[str, TrapInfoEntry] = {}
    for key in sorted(all_keys):
        prev = existing.get(key, DEFAULT_ENTRY)
        avatar = key in avatars if key in character_keys else prev.avatar
        if key in seen_prefabs:
            affects_path = key in path_affecting
        elif key in character_keys and key not in current_prefab_keys:
            affects_path = False
        else:
            affects_path = prev.affectsPath
        if key in boxes:
            box: BoxKind | None = boxes[key]
        elif key in character_keys:
            box = None
        else:
            box = prev.box

        entry = TrapInfoEntry(avatar=avatar, affectsPath=affects_path, box=box)
        if entry != DEFAULT_ENTRY:
            merged[key] = entry

    payload = TrapInfoMap.dump_json(merged, indent=2, exclude_defaults=True) + b"\n"
    replace_file(dest, payload)
    sync_directory(dest.parent)


def _token_prefab_bundles(
    client: Client, output_dir: OutputDir, diff_set: DiffSet
) -> set[str]:
    all_bundles = {
        bundle
        for asset, bundle in client.asset_to_bundle.items()
        if asset.startswith(TOKEN_PREFAB_ASSET_PREFIX)
    }
    if not (output_dir / TRAPS_FILE).is_file():
        return all_bundles
    return all_bundles & diff_set


@task("TrapInfo", priority=2, raw_subdir="trap_info")
async def trap_info(
    client: Client,
    output_dir: OutputDir,
    bundles: Annotated[set[str], Depends(_token_prefab_bundles)],
    character_table: Annotated[dict[str, Any], gamedata("excel/character_table.json")],
    roguelike_table: Annotated[
        dict[str, Any], gamedata("excel/roguelike_topic_table.json")
    ],
) -> None:
    if not isinstance(character_table, dict):
        raise ValueError("character_table.json must be a mapping")
    character_keys = set(character_table)
    avatars = extract_avatars(client.asset_to_bundle, character_keys)
    boxes = extract_roguelike_boxes(roguelike_table)
    current_prefab_keys = {
        asset.removeprefix(TOKEN_PREFAB_ASSET_PREFIX).lower()
        for asset in client.asset_to_bundle
        if asset.startswith(TOKEN_PREFAB_ASSET_PREFIX)
    }

    seen_prefabs: set[str] = set()
    path_affecting: set[str] = set()
    if bundles:
        expected_keys = {
            asset.removeprefix(TOKEN_PREFAB_ASSET_PREFIX).lower()
            for asset, bundle in client.asset_to_bundle.items()
            if bundle in bundles and asset.startswith(TOKEN_PREFAB_ASSET_PREFIX)
        }
        paths = await client.fetch_asset_bundles(list(bundles))
        seen_prefabs, path_affecting = await unpack_bundles([path for _, path in paths])
        missing = expected_keys - seen_prefabs
        if missing:
            sample = ", ".join(sorted(missing)[:5])
            raise ValueError(
                f"missing {len(missing)} expected token prefab(s) from unpacked "
                f"bundles (e.g. {sample})"
            )

    output_dir.mkdir(parents=True, exist_ok=True)
    await run_sync(merge_and_write)(
        output_dir / TRAPS_FILE,
        character_keys,
        avatars,
        boxes,
        current_prefab_keys,
        seen_prefabs,
        path_affecting,
    )
