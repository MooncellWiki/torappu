# Python 库与自定义任务

[English](../en/library.md) | 简体中文 · [返回 README](../../README.zh-CN.md)

## 作为 Python 库调用

`import torappu` 不会修改全局日志或 Sentry 配置（仅 CLI 入口会初始化它们）。以 wheel 方式安装时，可通过自定义 `torappu.Config(...)` 指定输出目录与资源路径。

```python
import anyio
import torappu

version = torappu.Version(
    client_version="2.7.61", res_version="26-08-07-14-53-29_30b8f0"
)


async def main() -> None:
    regional = torappu.get_config().for_region("TW")
    archived = await torappu.archive_gamedata(regional)
    print(archived.res_version, regional.gamedata_dir)

    # 运行指定解包任务，返回执行失败的任务名列表
    failed = await torappu.run_pipeline(version, include=["GameData"])

    # 或者直接复用缓存拉取单个 AssetBundle
    client = torappu.AssetBundleClient(version.res_version, torappu.get_config())
    try:
        await client.init(prefer_cached_manifest=True)
        bundle_path = await client.fetch_asset_bundle("charpack/char_002_amiya.ab")
    finally:
        await client.aclose()


anyio.run(main)
```

如需自定义目录，可构造 `torappu.Config(storage_dir=..., fbs_dir=..., assets_dir=...)` 并传入 `run_pipeline(..., config=config)` 或 `AssetBundleClient(res_version, config)`。

## 注册自定义任务

在调用 `run_pipeline` 之前，使用 `@task` 装饰一个 `async` 函数，它就会与内置任务一起参与调度；函数参数通过类型注解自动注入：

```python
from typing import Annotated

from torappu import Client, task
from torappu.core.tasks import OutputDir, changed_bundles


@task("MyIcons", priority=3, raw_subdir="my_icons")
async def my_icons(
    client: Client,
    output_dir: OutputDir,
    # 若该前缀下无变更资源，会自动跳过任务
    bundles: Annotated[set[str], changed_bundles("arts/ui/myicons/")],
) -> None:
    paths = await client.fetch_asset_bundles(list(bundles))
    output_dir.mkdir(parents=True, exist_ok=True)
    ...
```

`torappu` 与 `torappu.core.tasks` 提供的常用注入项：

- **直接按类型注入：** `Client`、`Config`、`Task`、`TaskContext`
- **内置依赖：** `OutputDir`、`DiffList`、`DiffSet`、`changed_bundles(*prefixes)`、`gamedata(path)`
- **自定义依赖：** `Depends(fn)`（支持同步或异步函数，抛出 `SkipTask` 即可跳过当前任务）
