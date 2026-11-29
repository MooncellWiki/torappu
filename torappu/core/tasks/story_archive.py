from typing import Annotated

from torappu.config import Config
from torappu.core.di import Depends
from torappu.core.story_archive import update_story_archive
from torappu.core.utils.thread import run_sync

from .base import TaskContext, UpstreamFailed, task
from .gamedata import gamedata


def _decoded_version(context: TaskContext) -> str | None:
    if gamedata.name in context.failed_tasks:
        raise UpstreamFailed(f"{gamedata.name} failed; story archive was not updated")
    # GameData may have been excluded when running StoryArchive on its own.
    version = context.client.version.res_version
    ready = context.client.config.gamedata_dir / version / ".gamedata-ready.json"
    return version if ready.is_file() else None


@task("StoryArchive", priority=1)
async def story_archive(
    res_version: Annotated[str | None, Depends(_decoded_version)], config: Config
) -> None:
    await run_sync(update_story_archive)(config.gamedata_dir, res_version)
