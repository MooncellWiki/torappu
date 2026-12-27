# Docker 使用指南

[English](../en/docker.md) | 简体中文 · [返回 README](../../README.zh-CN.md)

## 获取镜像

已发布多架构预构建镜像 `ghcr.io/mooncellwiki/torappu`（支持 `linux/amd64`、`linux/arm64`），也可以本地构建：

```bash
docker build -t torappu .
```

镜像已内置静态 `ffmpeg`，默认入口为 `torappu run`，直接在 `docker run` 后传入解包参数即可。

## 基本用法

```bash
# 全量解包
docker run --rm ghcr.io/mooncellwiki/torappu <CLIENT_VERSION> <RES_VERSION>

# 增量解包并筛选任务
docker run --rm ghcr.io/mooncellwiki/torappu <CLIENT_VERSION> <RES_VERSION> \
  -c <PREV_CLIENT_VERSION> -r <PREV_RES_VERSION> -i CharArts,MapPreview

# 传入环境变量（镜像不包含 .env）
docker run --rm --env-file .env \
  ghcr.io/mooncellwiki/torappu <CLIENT_VERSION> <RES_VERSION>
```

本地构建后，覆盖默认入口即可自动获取最新版本并按区服归档。

```bash
docker run --rm --entrypoint torappu --user "$(id -u):$(id -g)" \
  -v "$(pwd)/storage:/app/storage" torappu gamedata \
  --region TW --region KR --region JP --region EN
```

## 挂载与权限

容器默认以非 root 用户 `10001:10001` 运行，且 `HOME=/tmp`。

- **命名卷（Named Volume）：** 挂载全新的空卷到 `/app/storage` 即可直接使用，会自动继承 `10001:10001` 权限。
- **主机目录挂载（Rootful Docker）：** 在非 root 终端（`id -u != 0`）中通过 `--user "$(id -u):$(id -g)"` 指定宿主机用户，并挂载整个 `/app/storage`（不要只挂 `/app/storage/asset`，缓存目录同样需要写入权限）：

  ```bash
  mkdir -p storage
  docker run --rm --user "$(id -u):$(id -g)" --cap-drop=ALL \
    --security-opt=no-new-privileges \
    -v "$(pwd)/storage:/app/storage" \
    ghcr.io/mooncellwiki/torappu <CLIENT_VERSION> <RES_VERSION>
  ```

- **保持 UID 一致：** 后续运行请使用相同的 UID。已有文件需要归属于该 UID（仅靠组写权限在替换视频文件时会失败）。
- **自定义路径变量（`STORAGE_DIR`、`FBS_DIR`、`ASSETS_DIR`）：** 统一使用容器内绝对路径。由于 `HOME=/tmp`，`~` 会展开到 `/tmp` 且 `/root` 不可访问；覆盖 `STORAGE_DIR` 时请直接将可写目录挂到目标路径（非 root 用户无法在 `/` 下新建目录）：

  ```bash
  docker run --rm --user "$(id -u):$(id -g)" \
    -e STORAGE_DIR=/data -v "$(pwd)/storage:/data" \
    ghcr.io/mooncellwiki/torappu <CLIENT_VERSION> <RES_VERSION>
  ```

- **只读根文件系统：** 仍需额外挂载可写的 `/tmp` 并留足空间（用于缓存和视频解包临时文件）。

## Rootless Docker 与 Podman

- **Rootless Docker：** 挂载当前用户拥有的宿主机目录时，使用 `--user 0:0`（在 rootless 模式下容器内 root 映射的就是当前宿主机普通用户）。
- **Rootless Podman：** 使用 `--userns=keep-id` 保持宿主机 UID 映射：

  ```bash
  podman run --rm --userns=keep-id --user "$(id -u):$(id -g)" \
    -v "$(pwd)/storage:/app/storage:Z" \
    ghcr.io/mooncellwiki/torappu <CLIENT_VERSION> <RES_VERSION>
  ```

## 从旧版 root 容器迁移

如果之前使用的是旧版以 root 运行的镜像，升级前请先停止解包任务，再修正已有存储目录的归属：

```bash
# 主机目录挂载（在非 root 终端执行）
sudo chown -R "$(id -u):$(id -g)" storage

# 命名卷（按需替换卷名 torappu-storage 与目标 UID:GID）
docker run --rm --user 0:0 --entrypoint sh \
  -v torappu-storage:/app/storage ghcr.io/mooncellwiki/torappu \
  -c 'chown -R 10001:10001 /app/storage && chmod -R u+rwX /app/storage'
```
