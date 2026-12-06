"""The ``seekrelay-mcp`` command.

It sets the SIGINT and SIGTERM handlers before anything heavy is imported. Loading ``mcp``,
``jsonschema`` and ``seekrelay`` takes a noticeable time, and a signal in that window must not
print a traceback with installation paths or end with a negative exit code. Until the server's
own watcher takes over, and again after it is gone, a signal ends the process at once with the
fixed ``stopped`` line and exit code ``0``. The server keeps no state that could be lost.
"""

from __future__ import annotations

import contextlib
import os
import signal
from types import FrameType

__all__ = ["exit_on_signals", "main"]


def _exit_now(signum: int, frame: FrameType | None) -> None:
    name = "SIGTERM" if signum == signal.SIGTERM else "SIGINT"
    with contextlib.suppress(OSError):
        os.write(2, f"seekrelay-mcp: stopped ({name})\n".encode())
    os._exit(0)


def exit_on_signals() -> None:
    """Make SIGINT and SIGTERM end the process at once with exit code 0."""
    signal.signal(signal.SIGINT, _exit_now)
    signal.signal(signal.SIGTERM, _exit_now)


def main() -> int:
    exit_on_signals()
    from .server import main as serve

    return serve()
