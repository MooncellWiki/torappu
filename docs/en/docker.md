# Docker Guide

English | [简体中文](../zh-CN/docker.md) · [Back to README](../../README.md)

## Image

Prebuilt multi-arch images (`linux/amd64`, `linux/arm64`) are published to `ghcr.io/mooncellwiki/torappu`. You can also build locally:

```bash
docker build -t torappu .
```

The image includes static `ffmpeg` and uses `ENTRYPOINT ["torappu", "run"]`, so pass `torappu run` arguments directly to `docker run`.

## Basic Usage

```bash
# Full extraction
docker run --rm ghcr.io/mooncellwiki/torappu <CLIENT_VERSION> <RES_VERSION>

# Incremental diff and task filter
docker run --rm ghcr.io/mooncellwiki/torappu <CLIENT_VERSION> <RES_VERSION> \
  -c <PREV_CLIENT_VERSION> -r <PREV_RES_VERSION> -i CharArts,MapPreview

# Pass environment variables (.env is not copied into the image)
docker run --rm --env-file .env \
  ghcr.io/mooncellwiki/torappu <CLIENT_VERSION> <RES_VERSION>
```

After building locally, override the entrypoint to archive the latest regional versions.

```bash
docker run --rm --entrypoint torappu --user "$(id -u):$(id -g)" \
  -v "$(pwd)/storage:/app/storage" torappu gamedata \
  --region TW --region KR --region JP --region EN
```

## Storage & Permissions

The container runs as non-root user `10001:10001` with `HOME=/tmp`.

- **Named volumes:** Mounting a new, empty volume at `/app/storage` works out of the box (it inherits `10001:10001`).
- **Bind mounts (rootful Docker):** Run from a non-root shell (`id -u != 0`) and pass `--user "$(id -u):$(id -g)"`. Mount the whole `/app/storage` directory — mounting only `/app/storage/asset` is not enough because caches are also written under `/app/storage`.

  ```bash
  mkdir -p storage
  docker run --rm --user "$(id -u):$(id -g)" --cap-drop=ALL \
    --security-opt=no-new-privileges \
    -v "$(pwd)/storage:/app/storage" \
    ghcr.io/mooncellwiki/torappu <CLIENT_VERSION> <RES_VERSION>
  ```

- **Keep the UID consistent:** Existing output files must be owned by the runtime UID (group write permission alone is not enough when replacing video files).
- **Custom path variables (`STORAGE_DIR`, `FBS_DIR`, `ASSETS_DIR`):** Always use absolute paths inside the container. Since `HOME=/tmp`, `~` expands to `/tmp` and `/root` is inaccessible. Mount a writable volume over custom `STORAGE_DIR` paths (a non-root user cannot create new directories under `/`):

  ```bash
  docker run --rm --user "$(id -u):$(id -g)" \
    -e STORAGE_DIR=/data -v "$(pwd)/storage:/data" \
    ghcr.io/mooncellwiki/torappu <CLIENT_VERSION> <RES_VERSION>
  ```

- **Read-only root filesystem:** Make sure `/tmp` is still mounted writable with enough space for temporary video files and caches.

## Rootless Docker & Podman

- **Rootless Docker:** Use `--user 0:0` when writing to a host bind mount owned by your user (in rootless Docker, container root maps to your unprivileged host user).
- **Rootless Podman:** Keep host UID mapping with `--userns=keep-id`:

  ```bash
  podman run --rm --userns=keep-id --user "$(id -u):$(id -g)" \
    -v "$(pwd)/storage:/app/storage:Z" \
    ghcr.io/mooncellwiki/torappu <CLIENT_VERSION> <RES_VERSION>
  ```

## Migrating from Older Root Containers

If you previously ran an older root-based image, fix ownership of existing data before upgrading (stop any running extraction first):

```bash
# Bind mount (run from your non-root shell)
sudo chown -R "$(id -u):$(id -g)" storage

# Named volume (replace torappu-storage and 10001:10001 if needed)
docker run --rm --user 0:0 --entrypoint sh \
  -v torappu-storage:/app/storage ghcr.io/mooncellwiki/torappu \
  -c 'chown -R 10001:10001 /app/storage && chmod -R u+rwX /app/storage'
```
