# CLI, Output & Built-in Tasks

English | [简体中文](../zh-CN/usage.md) · [Back to README](../../README.md)

## Running the pipeline (`torappu run`)

```bash
# Full extraction for a version
torappu run <CLIENT_VERSION> <RES_VERSION>

# Incremental diff against a previous version (pass both -c and -r)
torappu run <CLIENT_VERSION> <RES_VERSION> \
  -c <PREV_CLIENT_VERSION> -r <PREV_RES_VERSION>

# Include or exclude tasks (comma-separated, exact case-sensitive names)
torappu run <CLIENT_VERSION> <RES_VERSION> -i GameData,CharArts,MapPreview
torappu run <CLIENT_VERSION> <RES_VERSION> -e Audio,Video
```

- Tasks run from lowest to highest priority; tasks with the same priority run concurrently.
- If a task fails, the remaining independent tasks continue running, dependent tasks are skipped with a warning, and `torappu run` exits with code `1`.

## Inspecting bundles (`torappu lookup`)

Look up which bundle contains an asset, download it via the shared cache, or dump Unity prefab typetrees for inspection:

```bash
# Search asset names by substring (prints up to 50 asset<TAB>bundle matches)
torappu lookup --search turdus

# Print bundle info without downloading
torappu lookup --resolve-only charpack/char_4224_turdus.ab

# Download and dump GameObject / MonoBehaviour typetrees
torappu lookup --dump /tmp/dump "battle/prefabs/[uc]projectiles/projectile_chr_turdus"

# Query a specific resource snapshot (defaults to the latest local snapshot)
torappu lookup --res 26-08-07-14-53-29_30b8f0 --dump /tmp/dump <ASSET_OR_BUNDLE>
```

| Option | Description |
| --- | --- |
| `--res <RES_VERSION>` | Target resource snapshot (works even without a local sync) |
| `--resolve-only` | Show bundle info without downloading (cannot be combined with `--dump`) |
| `--search` | Match arguments as case-insensitive substrings |
| `--dump <DIR>` | Dump `index.json` and MonoBehaviour JSONs under `<DIR>/<bundle>/` |
| `--verbose` | Show logs below `WARNING` |

## Output Layout

By default, everything is written under `storage/` (override with `STORAGE_DIR`):

```text
storage/
├── assetbundle/                # Cached AssetBundles
├── hot_update_list/            # Cached hot update lists per version
└── asset/
    ├── gamedata/
    │   ├── <res_version>/      # Decoded tables, levels, Lua, and stories
    │   ├── latest -> <res>     # Symlink to the latest decoded version (non-Windows)
    │   ├── all/levels/         # Latest level data accumulated across versions
    │   └── all/story/          # Latest story scripts accumulated across versions
    └── raw/
        ├── story_navigation/index.json  # PRTS story navigation
        ├── itemDemand.json     # Output of ItemDemand
        └── <subdir>/           # Extracted images, audio, video, Spine, etc.
```

## Built-in Tasks

Use these exact, case-sensitive names with `-i` / `-e`:

| Priority | Tasks |
| --- | --- |
| `0` | `GameData` |
| `1` | `BuildSkill`, `BuildingBuffIcon`, `FurnitureIcon`, `FurniturePreview`, `FurnitureTheme`, `ItemDemand`, `LevelArchive`, `Skill`, `StoryArchive`, `StoryNavigation`, `TileInfo` |
| `2` | `CharSpine`, `EnemyIcon`, `EnemyPrefabData`, `EnemySpine`, `ItemIcon`, `RoguelikeTopicItempic`, `TrapInfo` |
| `3` | `Audio`, `CampLogo`, `CharArts`, `CharAvatar`, `CharIllustLayout`, `CharPortrait`, `EliteIcon`, `MixStory`, `PlayerAvatar`, `PotentialIcon`, `ProfessionIcon`, `ProfessionLargeIcon`, `RarityIcon`, `SkinKV`, `SpecializedIcon`, `SubProfessionIcon`, `UniEquipDirection`, `UniEquipExtraType`, `UniEquipImage`, `UniEquipImageSmall`, `UniEquipType` |
| `4` | `Avg`, `MapPreview`, `MedalIcon` |
| `5` | `MedalDIY`, `Video` |

## PRTS story navigation

After `GameData`, `StoryNavigation` writes a single file served at
`/assets/story_navigation/index.json`. To rebuild from already decoded tables,
run `torappu run <CLIENT_VERSION> <RES_VERSION> -i StoryNavigation`.

The root contains `version` (schema 1), `resVersion` and ordered `chapters`.
Each chapter has `id`, `category`, `name`, `code` and `items`. An item groups the
parts of a stage or holds one standalone story. For example, TW-1 has two parts.

```json
{
  "code": "TW-1",
  "name": "缄默不言",
  "parts": [
    {"label": "行动前", "page": "TW-1 缄默不言/BEG", "path": "activities/act11d0/level_act11d0_01_beg"},
    {"label": "行动后", "page": "TW-1 缄默不言/END", "path": "activities/act11d0/level_act11d0_01_end"}
  ]
}
```

Categories in order are `main`, `sidestory`, `vignette`, `roguelike`, `sandbox`,
`april` and `special`. Main chapters use episode order, events use first opening
time, and items follow their first appearance in the review or archive.
`page` is the PRTS title. `path` is the lowercase script key relative to
`story/` without `.txt`. Historical scripts can be absent from the current game.

The task derives titles offline using the conventions in
[Ptilopsis_Bot](https://github.com/MooncellWiki/Ptilopsis_Bot/tree/33e16775b1a0dfb6c00fdbeb942f9eecbae3c424/ptilopsis/jobs).
Maintain exceptions, hidden entries, April events and legacy chapters in
[`story_navigation.json`](../../torappu/core/tasks/story_navigation.json).
An older build cannot replace a newer index. If a page disappears, publication
fails and keeps the previous index. Check the rules for missing or renamed pages.
