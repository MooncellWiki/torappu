from typing import Annotated

from torappu.config import Config
from torappu.core.di import Depends
from torappu.core.story_archive import update_story_archive
from torappu.core.utils.thread import run_sync

from .base import TaskContext, UpstreamFailed, task
from .gamedata import gamedata


def _decoded_version(context: TaskContext) -> str:
    if gamedata.name in context.failed_tasks:
        raise UpstreamFailed(f"{gamedata.name} failed; story archive was not updated")
    return context.client.version.res_version


@task("StoryArchive", priority=1)
async def story_archive(
    res_version: Annotated[str, Depends(_decoded_version)], config: Config
) -> None:
    await run_sync(update_story_archive)(config.gamedata_dir, res_version)
