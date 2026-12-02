"""Windows adaptations for the program-status reader and relay gate."""

from __future__ import annotations

import os


def _flag() -> bool:
    from omnigent.terminals import program_status

    return bool(getattr(program_status, "IS_WINDOWS", False))


def probe_relay(pid: int) -> None:
    """Raise ``OSError`` when the relay process is gone, without signalling it on Windows.

    :param pid: Relay process id, e.g. ``4242``.
    """
    if _flag():
        from omnigent.inner._proc import process_alive

        if not process_alive(pid):
            raise ProcessLookupError(pid)
        return
    os.kill(pid, 0)


def relay_supported() -> bool:
    """Whether the observer relay can run: it requires a POSIX PTY, not a captured Windows grid."""
    return not _flag()
