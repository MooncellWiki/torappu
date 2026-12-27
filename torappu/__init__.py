"""Arknights asset unpacker.

Usable both as a CLI (``run``, ``gamedata``, ``lookup``) and as a library::

    import anyio
    import torappu

    version = torappu.Version(client_version="2.7.61", res_version="26-...")
    failed = anyio.run(torappu.run_pipeline, version, None, [], ["GameData"])

Heavy submodules (UnityPy, PIL, ...) are imported lazily on first attribute
access so that ``import torappu`` stays cheap.
"""

import importlib
from importlib.metadata import version
from typing import TYPE_CHECKING

from .config import Config
from .regions import Region

if TYPE_CHECKING:
    from .core import discover_tasks, run_pipeline
    from .core.assets import AssetBundleClient
    from .core.client import Client
    from .core.di import Depends
    from .core.regions import archive_gamedata, latest_version
    from .core.tasks.base import SkipTask, Task, task
    from .models import Diff, Version

try:
    __version__ = version("torappu")
except Exception:
    __version__ = None

_config = Config()


def get_config() -> Config:
    return _config


__all__ = [
    "AssetBundleClient",
    "Client",
    "Config",
    "Depends",
    "Diff",
    "Region",
    "SkipTask",
    "Task",
    "Version",
    "__version__",
    "archive_gamedata",
    "discover_tasks",
    "get_config",
    "latest_version",
    "run_pipeline",
    "task",
]

_LAZY_EXPORTS = {
    "AssetBundleClient": ("torappu.core.assets", "AssetBundleClient"),
    "Client": ("torappu.core.client", "Client"),
    "Depends": ("torappu.core.di", "Depends"),
    "Diff": ("torappu.models", "Diff"),
    "SkipTask": ("torappu.core.tasks.base", "SkipTask"),
    "Task": ("torappu.core.tasks.base", "Task"),
    "Version": ("torappu.models", "Version"),
    "archive_gamedata": ("torappu.core.regions", "archive_gamedata"),
    "latest_version": ("torappu.core.regions", "latest_version"),
    "discover_tasks": ("torappu.core", "discover_tasks"),
    "run_pipeline": ("torappu.core", "run_pipeline"),
    "task": ("torappu.core.tasks.base", "task"),
}


def __getattr__(name: str):
    try:
        module_name, attr = _LAZY_EXPORTS[name]
    except KeyError:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}") from None
    return getattr(importlib.import_module(module_name), attr)
