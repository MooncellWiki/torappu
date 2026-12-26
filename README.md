# Torappu

English | [简体中文](README.zh-CN.md)

An Arknights (CN official Android) asset unpacker for game data, art, audio, video, and Spine assets. Usable as a CLI, Docker image, or Python library.

## Installation

**Requirements:** Python `>=3.13, <4.0`, [`uv`](https://docs.astral.sh/uv/) `>=0.13.4` (recommended), and [`ffmpeg`](https://ffmpeg.org/) on `PATH` (for audio/video tasks; already bundled in the Docker image).

```bash
git clone --recurse-submodules https://github.com/MooncellWiki/torappu.git
cd torappu
uv sync
```

If you already cloned without submodules, run `git submodule update --init --recursive` to fetch `OpenArknightsFBS`. You can also install with `pip install -e .`.

## Quick Start

### CLI

Inside the repo, run with `uv run torappu ...` (or `torappu ...` when installed globally; `python -m torappu` also works).

```bash
# Full extraction
torappu run <CLIENT_VERSION> <RES_VERSION>

# Incremental diff against a previous version
torappu run <CLIENT_VERSION> <RES_VERSION> \
  -c <PREV_CLIENT_VERSION> -r <PREV_RES_VERSION>

# Run only selected tasks, or skip specific ones (case-sensitive)
torappu run <CLIENT_VERSION> <RES_VERSION> -i GameData,CharArts,MapPreview
torappu run <CLIENT_VERSION> <RES_VERSION> -e Audio,Video

# Search assets or inspect a bundle's typetrees
torappu lookup --search turdus
```

### Rhodes Island Communication Channel

After WeedySecret exports a new snapshot, refresh the channel independently of game resource versions.

```bash
uv run torappu channel-assets /path/to/backup/communication_channel.json
```

This caches post images, covers, avatars and emoji by URL under `<STORAGE_DIR>/asset/raw/communication_channel/`. It replaces `index.json` only after all downloads succeed. Use `--audio-dir /path/to/library` to include local tracks you have permission to use, named `<post-id>.mp3`. Publish the directory under `/assets/communication_channel/` for the PRTS widget's `source=torappu` mode.

### Docker

Prebuilt multi-arch images (`linux/amd64`, `linux/arm64`) are available at `ghcr.io/mooncellwiki/torappu`, or build locally with `docker build -t torappu .`.

```bash
mkdir -p storage
docker run --rm --user "$(id -u):$(id -g)" \
  -v "$(pwd)/storage:/app/storage" \
  ghcr.io/mooncellwiki/torappu <CLIENT_VERSION> <RES_VERSION>
```

See the [Docker Guide](docs/en/docker.md) for permissions, named volumes, rootless Docker/Podman, and upgrading from older images.

## Configuration

Configure via environment variables or a `.env` file (`~` is expanded in paths):

| Variable | Default | Description |
| --- | --- | --- |
| `ENVIRONMENT` | `debug` | `debug` or `production` (also sets Sentry environment) |
| `LOG_LEVEL` | `DEBUG` | Log level |
| `TIMEOUT` | `10` | HTTP request timeout in seconds |
| `MAX_CONCURRENT_DOWNLOADS` | `16` | Max concurrent bundle downloads |
| `SENTRY_DSN` | *(unset)* | Optional Sentry DSN (CLI only) |
| `STORAGE_DIR` | `<repo>/storage` | Cache and extracted output directory |
| `FBS_DIR` | `<repo>/OpenArknightsFBS/FBS` | FlatBuffer `.fbs` schemas directory |
| `ASSETS_DIR` | `<repo>/assets` | Static assets directory |

## Documentation

- [CLI, Output & Built-in Tasks](docs/en/usage.md) — `run` / `lookup` options, output layout, and full task list
- [Docker Guide](docs/en/docker.md) — mounts, non-root permissions, rootless runtimes, and migration
- [Library & Custom Tasks](docs/en/library.md) — Python API and writing custom `@task` extensions

## Development

```bash
uv sync
uv run ruff check .
uv run ruff format .
git submodule update --remote OpenArknightsFBS
```

## License

[MIT](LICENSE)
