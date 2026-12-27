# Library & Custom Tasks

English | [简体中文](../zh-CN/library.md) · [Back to README](../../README.md)

## Using Torappu as a Library

Importing `torappu` has no global side effects — logging and Sentry are only configured by the CLI. When installed as a wheel, pass your own `torappu.Config(...)` to control where files are read and written.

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

    # Run selected tasks; returns names of tasks that failed
    failed = await torappu.run_pipeline(version, include=["GameData"])

    # Or fetch bundles directly using the shared cache
    client = torappu.AssetBundleClient(version.res_version, torappu.get_config())
    try:
        await client.init(prefer_cached_manifest=True)
        bundle_path = await client.fetch_asset_bundle("charpack/char_002_amiya.ab")
    finally:
        await client.aclose()


anyio.run(main)
```

Pass `config=torappu.Config(storage_dir=..., fbs_dir=..., assets_dir=...)` to `run_pipeline(..., config=config)` or `AssetBundleClient(res_version, config)` to override the default paths.

## Registering Custom Tasks

Decorate an `async` function with `@task` before calling `run_pipeline` to run it alongside the built-in tasks. Parameters are injected automatically by type annotation:

```python
from typing import Annotated

from torappu import Client, task
from torappu.core.tasks import OutputDir, changed_bundles


@task("MyIcons", priority=3, raw_subdir="my_icons")
async def my_icons(
    client: Client,
    output_dir: OutputDir,
    # Automatically skips the task if nothing under this prefix changed
    bundles: Annotated[set[str], changed_bundles("arts/ui/myicons/")],
) -> None:
    paths = await client.fetch_asset_bundles(list(bundles))
    output_dir.mkdir(parents=True, exist_ok=True)
    ...
```

Available injectables from `torappu` and `torappu.core.tasks`:

- **Direct types:** `Client`, `Config`, `Task`, `TaskContext`
- **Built-in helpers:** `OutputDir`, `DiffList`, `DiffSet`, `changed_bundles(*prefixes)`, `gamedata(path)`
- **Custom dependencies:** `Depends(fn)` (sync or async callable; raise `SkipTask` to skip the task)
