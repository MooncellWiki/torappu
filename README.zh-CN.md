# Torappu

[English](README.md) | 简体中文

明日方舟（国服安卓官服）资源解包工具，支持解包游戏数据、立绘、图标、音频、视频、Spine 等资源，可作为命令行工具、Docker 镜像或 Python 库使用。

## 安装

**环境要求：** Python `>=3.13, <4.0`、[`uv`](https://docs.astral.sh/uv/) `>=0.13.4`（推荐），以及 `PATH` 中的 [`ffmpeg`](https://ffmpeg.org/)（用于音频和视频解包；Docker 镜像已内置）。

```bash
git clone --recurse-submodules https://github.com/MooncellWiki/torappu.git
cd torappu
uv sync
```

如果克隆时未拉取子模块，请先执行 `git submodule update --init --recursive` 拉取 `OpenArknightsFBS`。也可以使用 `pip install -e .` 安装。

## 快速开始

### 命令行

在仓库内可使用 `uv run torappu ...`（全局安装后直接执行 `torappu ...`，也支持 `python -m torappu`）。

```bash
# 全量解包
torappu run <CLIENT_VERSION> <RES_VERSION>

# 对比上一版本做增量解包
torappu run <CLIENT_VERSION> <RES_VERSION> \
  -c <PREV_CLIENT_VERSION> -r <PREV_RES_VERSION>

# 只运行指定任务，或排除部分任务（区分大小写）
torappu run <CLIENT_VERSION> <RES_VERSION> -i GameData,CharArts,MapPreview
torappu run <CLIENT_VERSION> <RES_VERSION> -e Audio,Video

# 按关键词搜索资源或导出 AssetBundle 结构
torappu lookup --search turdus
```

### 罗德岛动态频道

任务 `CommunicationChannel` 与其他任务一起注册。默认从 Weedy 读取 `communication_channel.json`，也可通过 `COMMUNICATION_CHANNEL_SNAPSHOT` 指定本地快照。频道内容可以独立更新，任务无需 AssetBundle 变更即可执行。手动刷新时省略上一版参数。

```bash
uv run torappu run <CLIENT_VERSION> <RES_VERSION> -i CommunicationChannel
```

任务按 WebView 规格同步封面（w800）、大图（h1440）、头像（w96）和表情（w128），按 URL 去重。帖文音源从本地 `<STORAGE_DIR>/communication_channel/` 读取，可用 `COMMUNICATION_CHANNEL_AUDIO_DIR` 覆盖。优先按 `<资源 SHA-256>.mp3` 匹配并校验，兼容 `<帖子 ID>.mp3`。全部资源处理成功后原子替换 `<STORAGE_DIR>/asset/raw/communication_channel/index.json`。远端快照尚未发布（404）时跳过并保留已有索引。

将整个目录提供在 `/assets/communication_channel/`，PRTS 频道微件即可通过 `source=torappu` 使用。频道固定界面资源和背景音乐随微件打包。

### Docker

已提供多架构预构建镜像 `ghcr.io/mooncellwiki/torappu`（支持 `linux/amd64`、`linux/arm64`），也可以本地执行 `docker build -t torappu .` 构建。

```bash
mkdir -p storage
docker run --rm --user "$(id -u):$(id -g)" \
  -v "$(pwd)/storage:/app/storage" \
  ghcr.io/mooncellwiki/torappu <CLIENT_VERSION> <RES_VERSION>
```

关于挂载权限、命名卷、rootless Docker/Podman 及旧镜像迁移，见 [Docker 使用指南](docs/zh-CN/docker.md)。

## 配置

支持通过环境变量或 `.env` 文件配置（路径支持 `~` 展开）：

| 变量名 | 默认值 | 说明 |
| --- | --- | --- |
| `ENVIRONMENT` | `debug` | `debug` 或 `production`（同时作为 Sentry 环境名） |
| `LOG_LEVEL` | `DEBUG` | 日志级别 |
| `TIMEOUT` | `10` | HTTP 请求超时时间（秒） |
| `MAX_CONCURRENT_DOWNLOADS` | `16` | 最大并发下载数 |
| `SENTRY_DSN` | *(未设置)* | 可选，Sentry DSN（仅 CLI 生效） |
| `STORAGE_DIR` | `<repo>/storage` | 缓存与解包输出根目录 |
| `FBS_DIR` | `<repo>/OpenArknightsFBS/FBS` | FlatBuffer `.fbs` 定义目录 |
| `ASSETS_DIR` | `<repo>/assets` | 内置静态资源目录 |

## 详细文档

- [命令行、输出目录与内置任务](docs/zh-CN/usage.md) — `run` / `lookup` 参数、输出结构与完整任务列表
- [Docker 使用指南](docs/zh-CN/docker.md) — 目录挂载、非 root 权限、rootless 运行时与迁移说明
- [Python 库与自定义任务](docs/zh-CN/library.md) — 作为库调用及通过 `@task` 扩展自定义任务

## 开发

```bash
uv sync
uv run ruff check .
uv run ruff format .
git submodule update --remote OpenArknightsFBS
```

## 开源协议

[MIT](LICENSE)
