"""Console entrypoint for asset extraction, lookup and channel snapshots.

Registered as the ``torappu`` script in ``pyproject.toml``; ``python -m torappu``
routes here as well. Process-wide side effects (logging sinks, sentry,
faulthandler) live here on purpose so that importing :mod:`torappu` as a
library never touches them.
"""

import faulthandler
import logging
import sys

import anyio
import click

from torappu import __version__, get_config
from torappu.channel import channel_assets
from torappu.log import logger, setup_logging
from torappu.lookup import lookup
from torappu.models import Version


@click.group(context_settings={"help_option_names": ["-h", "--help"]})
@click.version_option(
    __version__,
    "-v",
    "--version",
    prog_name="torappu",
    message="%(prog)s: version %(version)s",
)
def cli() -> None:
    setup_logging()


async def _run_pipeline(
    version: Version, prev: Version | None, exclude: list[str], include: list[str]
) -> list[str]:
    import sentry_sdk
    from sentry_sdk.integrations.asyncio import enable_asyncio_integration
    from sentry_sdk.integrations.httpx2 import Httpx2Integration
    from sentry_sdk.integrations.logging import LoggingIntegration
    from sentry_sdk.integrations.loguru import LoguruIntegration

    from torappu.core import run_pipeline

    config = get_config()
    sentry_sdk.init(
        dsn=config.sentry_dsn,
        environment=config.environment,
        traces_sample_rate=1.0,
        attach_stacktrace=False,
        integrations=[
            LoguruIntegration(
                level=None, event_level=logging.ERROR, breadcrumb_level=logging.INFO
            ),
            LoggingIntegration(
                level=None, event_level=logging.ERROR, breadcrumb_level=logging.INFO
            ),
            Httpx2Integration(),
        ],
        data_collection={
            "user_info": False,
            "http_bodies": [],
            "url_query_params": {"mode": "off"},
            "stack_frame_variables": {"mode": "denylist"},
        },
    )
    # Patch the event loop created for this invocation of the CLI.
    enable_asyncio_integration()

    logger.info(f"Remote version: {version!r}, Local version: {prev!r}")
    with sentry_sdk.start_span(name="torappu.run") as span:
        failed = await run_pipeline(version, prev, exclude, include)
        if failed:
            span.status = "error"
        return failed


@cli.command()
@click.argument("client_version")
@click.argument("res_version")
@click.option("-c", "--prev-client-version", help="prev client version")
@click.option("-r", "--prev-res-version", help="prev res version")
@click.option(
    "-e", "--exclude", help="excluded tasks, if specified, these tasks will be excluded"
)
@click.option(
    "-i", "--include", help="included tasks, if specified, only these tasks will be run"
)
def run(
    client_version: str,
    res_version: str,
    prev_client_version: str | None,
    prev_res_version: str | None,
    exclude: str | None,
    include: str | None,
) -> None:
    """Diff RES_VERSION against the previous one and run every matching task.

    Exits 1 if the client cannot be initialised or if any task raised; a failing
    task never stops the others.
    """
    version = Version(res_version=res_version, client_version=client_version)
    prev = (
        Version(res_version=prev_res_version, client_version=prev_client_version)
        if prev_client_version and prev_res_version
        else None
    )

    try:
        failed = anyio.run(
            _run_pipeline,
            version,
            prev,
            (exclude and exclude.split(",")) or [],
            (include and include.split(",")) or [],
        )
    except Exception as exc:
        # hot update list / manifest / anon prefetch failed: nothing ran
        logger.opt(exception=exc).error("Pipeline aborted before running tasks")
        sys.exit(1)

    if failed:
        logger.error(f"{len(failed)} task(s) failed: {', '.join(failed)}")
        sys.exit(1)

    # run_pipeline returns without running anything when the version is unchanged.
    if prev != version:
        logger.info(
            f"Pipeline completed successfully for {client_version} {res_version}"
        )


cli.add_command(lookup)
cli.add_command(channel_assets)


def main() -> None:
    faulthandler.enable()
    try:
        cli()
    except KeyboardInterrupt:
        sys.exit(1)
