"""Platform selection for commands targeting local native terminal panes."""

from __future__ import annotations

import functools
import os
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from omnigent._platform import IS_WINDOWS

if TYPE_CHECKING:
    from omnigent.inner.terminal import TerminalInstance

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


# Waits before each further try. Windows gives every try the next local port.
MUX_CONNECT_WAITS_S = (0.1, 0.2, 0.4, 0.8)


def mux_not_reached(error: Any) -> bool:
    """Whether psmux failed because Windows had no local port for its connection.

    A psmux command connects to its server before it sends anything, and commands joined by
    ``;`` for one session share that connection. So nothing was typed, and any command can be
    repeated. The port was used for the same server moments ago (10048), or none is left (10055).

    :param error: What psmux wrote to its error output, as text or bytes.
    """
    text = error.decode(errors="replace") if isinstance(error, bytes) else str(error)
    return "(os error 10048)" in text or "(os error 10055)" in text


def run_reaching_mux(run: Callable[[], Any]) -> Any:
    """Call *run*, a ``subprocess.run`` of a multiplexer command, until it reached the server.

    :param run: Starts the command; it must capture the error output to be repeated.
    :returns: The last result, which may still be the failed connection.
    """
    for wait in MUX_CONNECT_WAITS_S:
        try:
            done = run()
        except subprocess.CalledProcessError as exc:
            if not mux_not_reached(exc.stderr):
                raise
        else:
            if done.returncode == 0 or not mux_not_reached(done.stderr):
                return done
        time.sleep(wait)
    return run()


def wrap_program_status(instance: TerminalInstance, command: list[str]) -> list[str]:
    """Wrap a prepared pane command with the opt-in program-status observer.

    Both multiplexer backends use it as ``_wrap_program_status``. Without relay support
    (native Windows) the command runs unwrapped and the terminal reads no status.
    """
    if instance.program_status_app is None:
        return command
    from omnigent.terminals import program_status

    if not program_status.program_status_relay_supported():
        instance.program_status = None
        return command

    status_path = instance.private_dir / "program-status.json"
    status_path.unlink(missing_ok=True)
    instance.program_status = program_status.ProgramStatusReader(status_path)
    return [
        sys.executable,
        str(Path(program_status.__file__)),
        "--state-file",
        str(status_path),
        "--app",
        instance.program_status_app,
        "--",
        *command,
    ]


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
