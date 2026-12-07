"""Idle runner process for the Windows runner pool.

Windows cannot fork a pre-imported zygote, so the host keeps a few of these
processes started ahead of time. Each one imports the runner graph, then blocks
on stdin for one JSON handoff line (``env``, ``cwd``, ``log_path``). On handoff it
becomes the runner exactly as the zygote child does, so the first message of a
new session skips the interpreter start and the import. EOF on stdin (host gone)
or the idle timeout ends the process without ever running a runner.

Run as ``python -P -m omnigent.runner.windows_pool_worker --idle-s <seconds>``.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import threading
from collections.abc import Callable
from typing import Any, TextIO

# Seconds an unclaimed worker lives before exiting on its own.
DEFAULT_IDLE_S = 600.0


def preload_runner_graph() -> None:
    """Import the modules a runner pulls in on its way to its first turn."""
    from omnigent.runner import _entry, app, native  # noqa: F401
    from omnigent.runner.background_titles import (  # noqa: F401
        claude_native,
        codex_native,
        sdk,
    )
    from omnigent.runtime.harnesses import _runner  # noqa: F401


def wait_for_handoff(stream: TextIO, idle_s: float) -> dict[str, Any] | None:
    """Block until the host sends the handoff line.

    :param stream: Text stream the host writes the handoff line to.
    :param idle_s: Seconds to wait before giving up.
    :returns: The decoded handoff, or ``None`` on timeout, EOF or a bad line.
    """
    received: list[str] = []
    arrived = threading.Event()

    def read_line() -> None:
        try:
            received.append(stream.readline())
        except (OSError, ValueError):
            received.append("")
        arrived.set()

    threading.Thread(target=read_line, name="pool-handoff-reader", daemon=True).start()
    if not arrived.wait(timeout=idle_s) or not received[0].strip():
        return None
    try:
        handoff = json.loads(received[0])
    except ValueError:
        return None
    return handoff if isinstance(handoff, dict) else None


def _apply_handoff(handoff: dict[str, Any]) -> None:
    """Take on the session's stdio, environment and working directory."""
    from omnigent.runner._zygote import _apply_child_env, _wire_child_stdio

    _wire_child_stdio(handoff.get("log_path"))
    _apply_child_env(handoff)
    if sys.platform == "win32":
        _rebind_win32_std_handles()
    os.chdir(handoff["cwd"])


def _rebind_win32_std_handles() -> None:
    """Point the Win32 standard handles at the redirected CRT descriptors.

    ``os.dup2`` only rewires the C runtime; children started without explicit
    pipes inherit the Win32 handles, which would still reference the NUL device.
    """
    import ctypes
    import msvcrt

    kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
    for fd, std_handle in ((0, -10), (1, -11), (2, -12)):
        # pyrefly: ignore[missing-attribute]  # Windows only
        kernel32.SetStdHandle(std_handle, msvcrt.get_osfhandle(fd))


def serve(
    idle_s: float,
    *,
    preload: Callable[[], None] = preload_runner_graph,
    entry: Callable[[], None] | None = None,
) -> int:
    """Preload, wait for a handoff and run the runner entry point.

    :param idle_s: Seconds to wait for a handoff before exiting.
    :param preload: Imports to finish before waiting, so a handoff is instant.
    :param entry: Function that runs the runner; defaults to ``_entry.main``.
    :returns: ``0`` when no handoff arrived; otherwise this does not return.
    """
    preload()
    handoff = wait_for_handoff(sys.stdin, idle_s)
    if handoff is None:
        return 0
    _apply_handoff(handoff)
    if entry is None:
        from omnigent.runner._entry import main as entry
    entry()
    return 0


def main() -> None:
    """Console entry point of the pool worker."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--idle-s", type=float, default=DEFAULT_IDLE_S)
    raise SystemExit(serve(parser.parse_args().idle_s))


if __name__ == "__main__":
    main()
