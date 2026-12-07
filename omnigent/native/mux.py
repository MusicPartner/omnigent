"""Platform selection for commands targeting local native terminal panes."""

from __future__ import annotations

import functools
import os
from pathlib import Path

from omnigent._platform import IS_WINDOWS

# Read only by mux_program(), so tests can pin the argv head without touching PATH lookup.
_HOST_MUX_IS_WINDOWS = IS_WINDOWS


def terminal_mux_program(*, windows: bool) -> str:
    """Return the host's terminal multiplexer executable.

    :param windows: Whether the terminal runs on native Windows.
    :returns: psmux's absolute path on native Windows (``"psmux"`` when it is not on
        ``PATH``, so a spawn fails as before), otherwise ``"tmux"``.
    """
    if not windows:
        return "tmux"
    found = psmux_on_path()
    return found if found is not None else "psmux"


def mux_program() -> str:
    """Return the multiplexer executable for this host: psmux on Windows, else ``tmux``.

    Every argv that drives a terminal multiplexer starts with this, never a literal.
    """
    return terminal_mux_program(windows=_HOST_MUX_IS_WINDOWS)


def psmux_on_path() -> str | None:
    """Return psmux from absolute ``PATH`` entries only, never the current directory.

    A bare ``psmux`` lets Windows run a ``psmux.exe`` planted in the workspace.
    """
    try:
        return _psmux_on_path_cached()
    except FileNotFoundError:
        return None


@functools.cache
def _psmux_on_path_cached() -> str:
    found = _search_psmux_on_path()
    if found is None:
        raise FileNotFoundError("psmux was not found on PATH")
    return found


def _search_psmux_on_path() -> str | None:
    extensions = (
        os.environ.get("PATHEXT", ".COM;.EXE;.BAT;.CMD").split(";") if IS_WINDOWS else [""]
    )
    for directory in os.environ.get("PATH", "").split(os.pathsep):
        directory = directory.strip('"')
        if not directory or not os.path.isabs(directory):
            continue
        for extension in extensions:
            candidate = Path(directory) / f"psmux{extension}"
            if candidate.is_file():
                return str(candidate)
    return None


def terminal_mux_command(socket_path: str, *, windows: bool) -> list[str]:
    """Build the command prefix for the host's terminal multiplexer.

    :param socket_path: Private multiplexer socket identifying the terminal.
    :param windows: Whether the terminal runs on native Windows.
    :returns: Multiplexer executable and socket arguments.
    """
    return [terminal_mux_program(windows=windows), "-S", socket_path]


def terminal_mux_load_buffer_args(
    buffer_name: str, paste_path: str, tmux_target: str, *, windows: bool
) -> tuple[str, ...]:
    """Build literal buffer-load arguments for the receiving pane's mux.

    psmux buffers belong to a session, so loading needs the paste target.
    POSIX tmux's load-buffer command does not accept a target argument.
    """
    target_args = ("-t", tmux_target) if windows else ()
    return ("load-buffer", "-b", buffer_name, *target_args, paste_path)


def terminal_mux_exit_status(raw_status: str | None, *, windows: bool) -> str | None:
    """Return only an exit status actually reported by the multiplexer.

    psmux's status field is a constant placeholder rather than the child's code.
    """
    return None if windows else raw_status
