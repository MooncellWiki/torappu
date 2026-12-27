"""One-shot synchronization of a region's current Android gamedata snapshot."""

from pathlib import Path

import httpx2
from tenacity import retry, stop_after_attempt

from torappu.config import Config
from torappu.consts import HEADERS
from torappu.core import GAMEDATA_TASKS, run_pipeline
from torappu.core.tasks.gamedata import DECODING_MARKER, READY_MARKER, publish_latest
from torappu.core.tasks.gamedata_archive import ArchiveIndex
from torappu.core.tasks.level_archive import LEVEL_ARCHIVE_SPEC
from torappu.core.tasks.story_archive import STORY_ARCHIVE_SPEC
from torappu.core.utils.path import resource_timestamp
from torappu.log import logger
from torappu.models import Version
from torappu.regions import ENDPOINTS


@retry(stop=stop_after_attempt(2), reraise=True)
async def latest_version(config: Config) -> Version:
    """Read the region's client/resource pair, keeping version strings intact."""
    async with httpx2.AsyncClient(timeout=config.timeout) as client:
        response = await client.get(ENDPOINTS[config.region].version, headers=HEADERS)
        response.raise_for_status()
        data = response.json()
    version = Version(
        client_version=data["clientVersion"], res_version=data["resVersion"]
    )
    resource_timestamp(version.res_version)
    if not version.client_version.strip():
        raise ValueError(f"missing client version for {config.region}")
    return version


def _archives_complete(root: Path, version: str) -> bool:
    for spec in (STORY_ARCHIVE_SPEC, LEVEL_ARCHIVE_SPEC):
        index = root / "all" / spec.index_name
        if not index.is_file() or not (root / "all" / spec.subdir).is_dir():
            return False
        archived = ArchiveIndex.model_validate_json(index.read_bytes())
        if version not in archived.folded_versions:
            return False
    return True


async def archive_gamedata(config: Config, *, force: bool = False) -> Version:
    """Sync a snapshot and its cumulative archives, retrying interrupted stages."""
    version = await latest_version(config)
    destination = config.gamedata_dir / version.res_version
    logger.info(
        f"{config.region} {version.client_version} {version.res_version} "
        f"→ {destination}"
    )
    tasks: tuple[str, ...] = GAMEDATA_TASKS
    if (
        not force
        and (destination / READY_MARKER).is_file()
        and not (destination / DECODING_MARKER).exists()
    ):
        await publish_latest(config.gamedata_dir, version.res_version)
        if _archives_complete(config.gamedata_dir, version.res_version):
            logger.info(f"{config.region} archive already complete")
            return version
        # An earlier run may have finished GameData but not both archives.
        tasks = tuple(name for name in tasks if name != "GameData")
    failed = await run_pipeline(version, include=tasks, config=config)
    if failed:
        raise RuntimeError(f"{config.region} failed tasks: {', '.join(failed)}")
    return version
