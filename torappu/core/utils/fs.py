"""Durable atomic file replacement helpers."""

import os
import sys
from collections.abc import Iterator
from contextlib import contextmanager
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


@contextmanager
def exclusive_lock(path: Path) -> Iterator[None]:
    """Hold an exclusive lock on ``path`` while the block runs."""
    with path.open("ab") as lock:
        if sys.platform == "win32":
            import msvcrt

            lock.seek(0)
            # Retries for about ten seconds, then raises.
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
            try:
                yield
            finally:
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            # Closing the file releases the lock, also when the process dies,
            # so a crash never leaves a stale lock behind.
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            yield
