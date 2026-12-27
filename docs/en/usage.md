# CLI, Output & Built-in Tasks

English | [简体中文](../zh-CN/usage.md) · [Back to README](../../README.md)

## Regional gamedata archives

```bash
torappu gamedata --region TW --region KR --region JP --region EN
torappu gamedata --region JP --force
torappu run --region JP 38.7.61 26-12-23-18-35-24_25c528
torappu lookup --region JP --search gamedata/excel/character_table
```

Each invocation of `gamedata` discovers the latest Android version per region, then runs `GameData`, `StoryArchive` and `LevelArchive`. Regions run sequentially. A failed region does not block the others. The command lists failures and exits nonzero. It skips complete versions, retries interrupted decoding and reuses decoded files if only a cumulative archive is incomplete. Pass `--force` to decode again.

Region names are case-insensitive. The default is `TORAPPU_REGION` or CN. CN keeps the existing paths. Other regions add an uppercase directory under each of `assetbundle/`, `hot_update_list/`, `asset/gamedata/` and `asset/raw/`. For example, `storage/asset/gamedata/JP/<res_version>/` has its own neighboring `latest`, `all/story` and `all/levels` for JP.

Use `run --region` for an explicit version. Outside CN, omitting `-i` selects the three gamedata tasks. OpenArknightsFBS supplies the schema mapping in `regions.json`. A mismatched table hash stops decoding. For older layouts, set `FBS_DIR` to a standalone directory with the matching schemas.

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

[Story effect archives and incremental updates](avg-effects.md)

## Built-in Tasks

Use these exact, case-sensitive names with `-i` / `-e`:

| Priority | Tasks |
| --- | --- |
| `0` | `GameData` |
| `1` | `BuildSkill`, `BuildingBuffIcon`, `FurnitureIcon`, `FurniturePreview`, `FurnitureTheme`, `ItemDemand`, `LevelArchive`, `Skill`, `StoryArchive`, `StoryNavigation`, `TileInfo` |
| `2` | `CharSpine`, `EnemyIcon`, `EnemyPrefabData`, `EnemySpine`, `ItemIcon`, `RoguelikeTopicItempic`, `TrapInfo` |
| `3` | `Audio`, `AvgEffects`, `CampLogo`, `CharArts`, `CharAvatar`, `CharIllustLayout`, `CharPortrait`, `EliteIcon`, `MixStory`, `PlayerAvatar`, `PotentialIcon`, `ProfessionIcon`, `ProfessionLargeIcon`, `RarityIcon`, `SkinKV`, `SpecializedIcon`, `SubProfessionIcon`, `UniEquipDirection`, `UniEquipExtraType`, `UniEquipImage`, `UniEquipImageSmall`, `UniEquipType` |
| `4` | `Avg`, `MapPreview`, `MedalIcon` |
| `5` | `MedalDIY`, `Video` |
