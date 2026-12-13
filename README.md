# Torappu

An Arknights (CN official Android) asset unpacker and extraction pipeline, usable as a CLI, Docker image, or Python library.

## Features

- **Incremental extraction** — Diffs `hot_update_list` against a previous version and caches downloaded AssetBundles for reuse across runs.
- **Game data decoding** — Decodes `gamedata/*` tables, levels, Lua scripts, and stories using client-matched converters (FlatBuffers via `OpenArknightsFBS`, AES-encrypted tables, BSON, JSON/text) and maintains a cumulative story archive.
- **Asset extraction pipeline** — 40 built-in tasks covering character illustrations, spines, portraits/avatars, UI/skill/item/medal/furniture icons, audio (WAV/MP3), cutscenes (CRI USM → MP4), AVG assets, map previews, and item demand.
- **Reverse-engineering lookup** — Resolves asset or bundle names against any snapshot and dumps Unity GameObject/MonoBehaviour typetrees (`torappu lookup`).
- **Extensible library API** — Priority-scheduled async pipeline (`anyio`) with FastAPI-style dependency-injected `@task` registration.
- **Container ready** — Multi-arch (`linux/amd64`, `linux/arm64`) non-root Docker images with static `ffmpeg` preinstalled.

## Installation

### Requirements

- Python `>=3.13, <4.0`
- [`uv`](https://docs.astral.sh/uv/) `>=0.13.4` (recommended)
- [`ffmpeg`](https://ffmpeg.org/) on `PATH` (required by the `Audio` and `Video` tasks; bundled in the Docker image)
- Git submodule [`OpenArknightsFBS`](https://github.com/MooncellWiki/OpenArknightsFBS) for FlatBuffer schemas

### Setup

```bash
# Clone with the OpenArknightsFBS submodule
git clone --recurse-submodules https://github.com/MooncellWiki/torappu.git
cd torappu

# Or initialize the submodule in an existing clone
git submodule update --init --recursive

# Install dependencies (recommended)
uv sync

# Or install editable with pip
pip install -e .
```

## Configuration

Settings are read from environment variables or a local `.env` file (not copied into the Docker image). Tilde (`~`) expansion applies to path variables.

| Variable | Default | Description |
| --- | --- | --- |
| `ENVIRONMENT` | `debug` | `debug` or `production` (also sets the Sentry environment) |
| `LOG_LEVEL` | `DEBUG` | Loguru log level |
| `TIMEOUT` | `10` | HTTP request timeout in seconds |
| `MAX_CONCURRENT_DOWNLOADS` | `16` | Maximum concurrent bundle downloads |
| `SENTRY_DSN` | *(unset)* | Optional Sentry DSN (CLI only) |
| `STORAGE_DIR` | `<repo>/storage` | Root directory for bundle cache and extracted assets |
| `FBS_DIR` | `<repo>/OpenArknightsFBS/FBS` | Directory containing FlatBuffer `.fbs` schemas |
| `ASSETS_DIR` | `<repo>/assets` | Static assets (`ResourceManifest.fbs`, item icon backgrounds) |

## CLI Usage

Installing the package provides the `torappu` console script (`uv run torappu ...` inside the repo; `python -m torappu` routes to the same CLI). Use `torappu -v` / `--version` to print the installed version.

### Extraction pipeline (`torappu run`)

```bash
# Full extraction for a version
torappu run <CLIENT_VERSION> <RES_VERSION>

# Incremental diff against a previous version (pass both -c and -r)
torappu run <CLIENT_VERSION> <RES_VERSION> \
  -c <PREV_CLIENT_VERSION> -r <PREV_RES_VERSION>

# Run only selected tasks, or exclude specific tasks (comma-separated, case-sensitive)
torappu run <CLIENT_VERSION> <RES_VERSION> -i GameData,CharArts,MapPreview
torappu run <CLIENT_VERSION> <RES_VERSION> -e Audio,Video
```

- Tasks run in ascending priority order; tasks at the same priority run concurrently.
- A failing task is logged and does not stop other tasks. Downstream tasks depending on a failed task (such as `gamedata()` after `GameData` fails) are skipped with a warning.
- `torappu run` exits `1` if client initialization fails or if any task raises.

### Asset lookup & typetree dump (`torappu lookup`)

Resolves asset names, bundle names, or unique substrings through the manifest and shared bundle cache:

```bash
# Search asset names by substring (prints asset<TAB>bundle, up to 50 matches)
torappu lookup --search turdus

# Print bundle mapping without downloading
torappu lookup --resolve-only charpack/char_4224_turdus.ab

# Download a bundle and dump all GameObject / MonoBehaviour typetrees
torappu lookup --dump /tmp/dump "battle/prefabs/[uc]projectiles/projectile_chr_turdus"

# Query a specific snapshot (defaults to the newest local snapshot)
torappu lookup --res 26-08-07-14-53-29_30b8f0 --dump /tmp/dump <ASSET_OR_BUNDLE>
```

Options:

- `--res <RES_VERSION>`: Target snapshot (works even if not synced locally; defaults to the latest snapshot under `gamedata` or `hot_update_list`).
- `--resolve-only`: Print bundle metadata without downloading (mutually exclusive with `--dump`).
- `--search`: Treat arguments as case-insensitive substrings and list matching assets.
- `--dump <DIR>`: Write `index.json` and per-MonoBehaviour `<serializedFile>_<pathID>.json` files under `<DIR>/<sanitized-bundle>/` (stale `*.json` files are cleared first).
- `--verbose`: Keep the configured `LOG_LEVEL` instead of silencing logs below `WARNING`.

## Docker

Prebuilt multi-arch images (`linux/amd64`, `linux/arm64`) are published to `ghcr.io/mooncellwiki/torappu`, or you can build locally:

```bash
docker build -t torappu .
```

The image bundles static `ffmpeg` and sets `ENTRYPOINT ["torappu", "run"]`.

```bash
# Basic extraction
docker run --rm torappu <CLIENT_VERSION> <RES_VERSION>

# Incremental diff with specific tasks
docker run --rm torappu <CLIENT_VERSION> <RES_VERSION> \
  -c <PREV_CLIENT_VERSION> -r <PREV_RES_VERSION> -i CharArts,MapPreview

# Bind mount (rootful Docker, run from a non-root shell so id -u != 0)
mkdir -p storage
docker run --rm --user "$(id -u):$(id -g)" --cap-drop=ALL \
  --security-opt=no-new-privileges \
  -v "$(pwd)/storage:/app/storage" \
  torappu <CLIENT_VERSION> <RES_VERSION>

# Pass environment variables (.env is not copied into the image)
docker run --rm -e ENVIRONMENT=production -e SENTRY_DSN=<dsn> \
  torappu <CLIENT_VERSION> <RES_VERSION>
docker run --rm --env-file .env torappu <CLIENT_VERSION> <RES_VERSION>
```

### Runtime permissions & mounts

- **Non-root user (`10001:10001`)**: Source files and dependencies are root-owned and read-only; extraction writes to `/app/storage` with `HOME=/tmp`.
- **Pre-created storage layout**: `/app/storage` and its `asset`, `assetbundle`, and `hot_update_list` subdirectories are owned by `10001:10001` (`0755`). New, empty Docker named volumes mounted at those paths inherit that ownership.
- **Overriding `--user`**: Mount the entire `/app/storage` directory owned by the chosen runtime UID. Mounting only `/app/storage/asset` is insufficient because `assetbundle` and `hot_update_list` also require write access.
- **Consistent ownership**: Keep the same runtime UID across runs. Default umask is `022`, and group write alone is not enough because the `Video` task preserves timestamps when replacing files, which requires file ownership.
- **Custom path variables**: Always use absolute container paths for `STORAGE_DIR`, `FBS_DIR`, and `ASSETS_DIR`. Because `HOME=/tmp`, `~/storage` expands to `/tmp/storage` (and `/root` is inaccessible). Pre-create or mount a writable volume over custom `STORAGE_DIR` targets; a non-root process cannot create directories directly under `/`.
- **Writable `/tmp`**: Required for home/cache files and temporary demux/MP4 files in the `Video` task (mount a writable `/tmp` with sufficient space when using a read-only root filesystem).

<details>
<summary>Rootless runtimes, custom STORAGE_DIR, and migrating from root containers</summary>

#### Rootless Docker & Podman

Rootless runtimes map container IDs differently from rootful Docker:

- **Rootless Docker**: `--user 0:0` maps to the unprivileged host user and can write a bind mount owned by that user (whereas `--user "$(id -u):$(id -g)"` maps to subordinate UIDs).
- **Rootless Podman**: Preserve the host identity with `--userns=keep-id`:

  ```bash
  podman run --rm --userns=keep-id --user "$(id -u):$(id -g)" \
    -v "$(pwd)/storage:/app/storage:Z" torappu <CLIENT_VERSION> <RES_VERSION>
  ```

#### Custom `STORAGE_DIR`

Mount a prepared writable directory over the target path:

```bash
docker run --rm --user "$(id -u):$(id -g)" \
  -e STORAGE_DIR=/data -v "$(pwd)/storage:/data" \
  torappu <CLIENT_VERSION> <RES_VERSION>
```

#### Migrating storage from older root-running containers

Changing `--user` or upgrading the image does not migrate ownership of existing files. Stop extraction first, then run one of the following:

- **Bind mount** (run from your non-root shell):

  ```bash
  sudo chown -R "$(id -u):$(id -g)" storage
  ```

- **Docker named volume** (replace `torappu-storage` and `10001:10001` as needed):

  ```bash
  docker run --rm --user 0:0 --entrypoint sh \
    -v torappu-storage:/app/storage torappu \
    -c 'chown -R 10001:10001 /app/storage && chmod -R u+rwX /app/storage'
  ```

</details>

## Library Usage

`import torappu` is lazy and side-effect-free (it does not configure `loguru` or `sentry_sdk`; only the CLI does). Pass a custom `torappu.Config(...)` to keep outputs outside the package directory when installed as a wheel.

```python
import anyio
import torappu

version = torappu.Version(
    client_version="2.7.61", res_version="26-08-07-14-53-29_30b8f0"
)


async def main() -> None:
    # Run selected pipeline tasks; returns names of tasks that raised
    failed = await torappu.run_pipeline(version, include=["GameData"])

    # Or drive the bundle cache directly
    client = torappu.AssetBundleClient(version.res_version, torappu.get_config())
    try:
        await client.init(prefer_cached_manifest=True)
        bundle_path = await client.fetch_asset_bundle("charpack/char_002_amiya.ab")
    finally:
        await client.aclose()


anyio.run(main)
```

### Registering custom tasks

Tasks are `async` functions decorated with `@task(name, priority=..., raw_subdir=...)` whose parameters are injected by type annotation. Register a task before calling `run_pipeline` to have it scheduled alongside built-in tasks:

```python
from typing import Annotated

from torappu import Client, task
from torappu.core.tasks import OutputDir, changed_bundles


@task("MyIcons", priority=3, raw_subdir="my_icons")
async def my_icons(
    client: Client,
    output_dir: OutputDir,
    # Raises SkipTask when nothing under the prefix changed
    bundles: Annotated[set[str], changed_bundles("arts/ui/myicons/")],
) -> None:
    paths = await client.fetch_asset_bundles(list(bundles))
    output_dir.mkdir(parents=True, exist_ok=True)
    ...
```

Common injectables from `torappu` and `torappu.core.tasks`:

- Direct annotations: `Client`, `Config`, `Task`, `TaskContext`
- Built-in dependencies: `OutputDir`, `DiffList`, `DiffSet`, `changed_bundles(*prefixes)`, `gamedata(path)`, and custom `Depends(fn)` callables

## Output Layout & Built-in Tasks

### Storage layout

```text
storage/
├── assetbundle/                # Cached Unity AssetBundles
├── hot_update_list/            # Cached hot_update_list metadata per res_version
└── asset/
    ├── gamedata/
    │   ├── <res_version>/      # Decoded tables, levels, lua, story scripts (+ .gamedata-ready.json)
    │   ├── latest -> <res>     # Symlink to most recently decoded res_version (non-Windows)
    │   └── all/
    │       ├── .index.json     # Cumulative story archive index
    │       └── story/          # Latest story scripts across all folded versions
    └── raw/
        ├── itemDemand.json     # Output of ItemDemand
        └── <raw_subdir>/       # Output of each raw extraction task
```

### Built-in tasks

Task names are exact and case-sensitive when passed to `-i` / `-e`.

| Priority | Tasks |
| --- | --- |
| `0` | `GameData` |
| `1` | `BuildSkill`, `BuildingBuffIcon`, `FurnitureIcon`, `FurniturePreview`, `FurnitureTheme`, `ItemDemand`, `Skill`, `StoryArchive` |
| `2` | `CharSpine`, `EnemyIcon`, `EnemySpine`, `ItemIcon`, `RoguelikeTopicItempic` |
| `3` | `Audio`, `CampLogo`, `CharArts`, `CharAvatar`, `CharIllustLayout`, `CharPortrait`, `EliteIcon`, `MixStory`, `PlayerAvatar`, `PotentialIcon`, `ProfessionIcon`, `ProfessionLargeIcon`, `RarityIcon`, `SkinKV`, `SpecializedIcon`, `SubProfessionIcon`, `UniEquipDirection`, `UniEquipExtraType`, `UniEquipImage`, `UniEquipImageSmall`, `UniEquipType` |
| `4` | `Avg`, `MapPreview`, `MedalIcon` |
| `5` | `MedalDIY`, `Video` |

### Story archive (`StoryArchive`)

`StoryArchive` runs after `GameData` (priority `1`) and folds decoded story scripts into `storage/asset/gamedata/all/story/`:

- **Precedence & retention**: The newest resource timestamp wins for each script path; scripts absent from newer versions stay in the archive. Scripts under `story/[uc]info/` are excluded.
- **Eligibility & repair**: Historical directories without `.gamedata-ready.json` are accepted, already-folded versions are skipped on ordinary runs, and scriptless directories are folded once they have a ready marker. Re-decoding a version lets `StoryArchive` add missing scripts and replace incomplete copies still attributed to that version.
- **Decode-in-progress safety**: `GameData` creates `.gamedata-decoding` before writing and removes it after writing `.gamedata-ready.json` (keeping any previous ready marker intact during a re-decode). `StoryArchive` skips directories containing `.gamedata-decoding` with a warning so partial or interrupted decodes are never folded or used for repair; the next successful `GameData` run removes the file.
- **Index & conflict handling**: `all/.index.json` records folded versions and each script's `res_version`, keyed by lowercase paths relative to `story/` without `.txt` (existing v1 indexes are upgraded to v2 automatically). Inputs at the same timestamp normalizing to the same key must have identical bytes unless superseded by a newer timestamp. If the indexed input is gone, the published archive script is used for comparison; if that is also missing, it is restored from remaining inputs with a warning.
- **Locking & atomic writes**: Runs acquire an exclusive lock on `gamedata/.story-archive.lock`. Changed scripts (replacing symlinks/hard links with standalone files) and then `.index.json` are written to temporary files, flushed/fsynced, and atomically renamed into place. If a run is interrupted, rerun that resource version to finish its scripts.

## Project Structure

```text
.
├── torappu/
│   ├── cli.py              # Click CLI entrypoint (run, lookup) & logging/Sentry setup
│   ├── config.py           # Pydantic settings & filesystem layout
│   ├── lookup.py           # Asset/bundle resolver & Unity typetree dumper
│   └── core/
│       ├── assets.py       # AssetBundleClient (manifest, downloads, cache)
│       ├── client.py       # Pipeline Client (version diff, anon/refs prefetch)
│       ├── di.py           # Dependency injection (Depends, Resolver)
│       ├── tasks/          # @task framework, shared dependencies, and 40 built-in tasks
│       └── utils/          # Anyio concurrency helpers, path & UnityPy utilities
├── OpenArknightsFBS/       # FlatBuffer schemas (git submodule)
├── assets/                 # ResourceManifest.fbs & item icon backgrounds
├── scripts/                # Standalone maintenance and one-off unpacking scripts
└── storage/                # Default cache and extracted asset output directory
```

## Development

```bash
# Install runtime + dev dependencies (ruff, pre-commit)
uv sync

# Lint and format
uv run ruff check .
uv run ruff format .

# Optional: install git pre-commit hooks
uv run pre-commit install

# Update FlatBuffer schemas submodule
git submodule update --remote OpenArknightsFBS
```

CI checks formatting/linting with Ruff and static types with Pyright (configured in `pyproject.toml`).

## License

[MIT](LICENSE)
