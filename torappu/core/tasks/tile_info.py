"""Extract ``stage_table.tileInfo`` into a compact JSON for frontend consumers.

``excel/stage_table.json`` is ~12 MB, whereas ``tileInfo`` is ~15 KB. Exporting
it separately lets widgets stay up to date with new stage tiles without fetching
the full stage table. Entries from earlier versions are preserved so retired
archived levels keep their tile descriptions even if a key leaves future tables.
"""

from pathlib import Path
from typing import Annotated, Any

from pydantic import BaseModel, TypeAdapter

from torappu.core.utils.fs import replace_file, sync_directory
from torappu.core.utils.thread import run_sync

from .base import task
from .params import OutputDir, gamedata

TILES_FILE = "tiles.json"


class TileInfoEntry(BaseModel):
    name: str
    description: str
    isFunctional: bool


TileInfoMap = TypeAdapter(dict[str, TileInfoEntry])


def extract_tile_info(stage_table: dict[str, Any]) -> dict[str, TileInfoEntry]:
    raw_tiles = stage_table.get("tileInfo")
    if not isinstance(raw_tiles, dict):
        raise ValueError("stage_table.json is missing a tileInfo mapping")

    result: dict[str, TileInfoEntry] = {}
    for key, raw_entry in raw_tiles.items():
        if not isinstance(key, str) or not isinstance(raw_entry, dict):
            raise ValueError(f"invalid tileInfo entry for {key!r}")
        entry_key = raw_entry.get("tileKey")
        if entry_key is not None and entry_key != key:
            raise ValueError(
                f"tileInfo key mismatch: map key {key!r} != tileKey {entry_key!r}"
            )
        result[key] = TileInfoEntry.model_validate(raw_entry)
    return result


def merge_and_write(dest: Path, current: dict[str, TileInfoEntry]) -> None:
    existing = TileInfoMap.validate_json(dest.read_bytes()) if dest.is_file() else {}
    merged = {**existing, **current}
    payload = TileInfoMap.dump_json(dict(sorted(merged.items())), indent=2) + b"\n"
    replace_file(dest, payload)
    sync_directory(dest.parent)


@task("TileInfo", priority=1, raw_subdir="tile_info")
async def tile_info(
    output_dir: OutputDir,
    stage_table: Annotated[dict[str, Any], gamedata("excel/stage_table.json")],
) -> None:
    entries = extract_tile_info(stage_table)
    output_dir.mkdir(parents=True, exist_ok=True)
    await run_sync(merge_and_write)(output_dir / TILES_FILE, entries)
