import importlib
import pkgutil
from collections import defaultdict
from collections.abc import Collection

import anyio

from torappu import Region, get_config
from torappu.config import Config
from torappu.log import logger
from torappu.models import Diff, Version

from .client import Client
from .tasks.base import SkipTask, Task, UpstreamFailed, registered_tasks

GAMEDATA_TASKS = ("GameData", "StoryArchive", "LevelArchive")

TASKS_MODULE_PATH = importlib.import_module("torappu.core.tasks").__path__


def discover_tasks() -> dict[int, list[Task]]:
    """Every registered task grouped by ``priority`` (ascending).

    Imports every ``torappu.core.tasks.*`` module first, which is what
    registers the built-in tasks; tasks registered by the caller (any module
    that used ``@task`` before this call) are included as well.
    """
    for _, name, _ in pkgutil.iter_modules(TASKS_MODULE_PATH):
        importlib.import_module(f"torappu.core.tasks.{name}")

    registry: defaultdict[int, list[Task]] = defaultdict(list)
    for task in registered_tasks():
        registry[task.priority].append(task)
    return dict(sorted(registry.items()))


async def check_and_run_task(
    task: Task, client: Client, diff: list[Diff], failed: list[str]
) -> None:
    try:
        kwargs = await task.resolve(client, diff, failed)
        logger.info(f"Starting task {task.name}")
        await task.func(**kwargs)
    except UpstreamFailed as reason:
        logger.warning(f"Skipping task {task.name}: {reason}")
    except SkipTask as reason:
        detail = f": {reason}" if str(reason) else ""
        logger.info(f"Skipping task {task.name}{detail}")
    except Exception as e:
        logger.opt(exception=e).error(f"Running {task.name} failed.")
        failed.append(task.name)
    else:
        logger.info(f"Finished task {task.name}")


async def run_pipeline(
    version: Version,
    prev: Version | None = None,
    exclude: Collection[str] = (),
    include: Collection[str] = (),
    *,
    config: Config | None = None,
) -> list[str]:
    """Run every task whose dependencies accept the ``prev`` -> ``version`` diff.

    With no explicit includes, CN runs the full pipeline and the other
    regions run GameData plus the story and level archives.
    Tasks of the same priority run concurrently; priorities run in ascending
    order. A task raising is logged and does not stop the others; the names of
    such tasks are returned. A task whose input comes from one of them (e.g.
    ``gamedata()`` after ``GameData`` failed) is skipped with a warning instead
    of being counted again. Failing to initialise the client (hot update list,
    manifest, anon prefetch) raises instead, since nothing can run without it.
    """
    if prev == version:
        logger.info("Version did not change, skipping running")
        return []

    config = config or get_config()
    if config.region is not Region.CN and not include:
        include = GAMEDATA_TASKS
    client = Client(version, prev, config)
    failed: list[str] = []
    try:
        # GameData fetches its own bundles through the resource index. The
        # other anon/refs bundles are only needed for non-gamedata tasks.
        data_only = bool(include) and set(include).issubset(GAMEDATA_TASKS)
        await client.init(prefetch_anon=not data_only)
        diff = client.diff()

        for priority, tasks in discover_tasks().items():
            logger.info(f"Checking for tasks in priority {priority}...")

            async with anyio.create_task_group() as tg:
                for task in tasks:
                    input_name = task.name
                    if (exclude and input_name in exclude) or (
                        include and input_name not in include
                    ):
                        continue

                    tg.start_soon(check_and_run_task, task, client, diff, failed)
    finally:
        await client.aclose()

    return failed
