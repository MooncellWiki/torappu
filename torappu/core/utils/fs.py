"""Durable atomic file replacement helpers."""

import os
import sys
from pathlib import Path
from uuid import uuid4


def sync_directory(path: Path) -> None:
    """Fsync ``path`` so created or renamed entries are durable (no-op on Windows)."""
    if sys.platform == "win32":
        return
    descriptor = os.open(path, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def replace_file(path: Path, content: bytes) -> None:
    """Replace ``path`` atomically so readers see either the old or the new bytes.

    The caller calls :func:`sync_directory` on ``path.parent`` when the rename
    itself must be durable before a subsequent publish step.
    """
    # Use the normal output umask so the service reading the shared volume can
    # serve these files. The temporary file is on the same filesystem as path.
    temporary = path.with_name(f".{uuid4().hex}.tmp")
    output = temporary.open("xb")
    try:
        with output:
            output.write(content)
            output.flush()
            os.fsync(output.fileno())
        # A rename replaces a symbolic or hard link instead of writing
        # through it, so the other names keep their contents.
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
