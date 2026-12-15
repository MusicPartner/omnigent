"""Start the Omnigent host at Windows logon through the per-user ``Run`` registry key.

No admin rights, no visible window (a ``pythonw`` launcher starts the host with a hidden
console), no secrets in the stored command: the host reads its credentials at startup.
"""

from __future__ import annotations

import argparse
import contextlib
import importlib
import os
import platform
import subprocess
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from omnigent.process_logging import data_dir

RUN_KEY_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_VALUE_NAME = "OmnigentHost"
ENTRY_MODULE = "omnigent.host.windows_service"
HOST_ENTRY_MODULE = "omnigent.host.service_entry"
_STOP_TIMEOUT_SECONDS = 5.0


@dataclass(frozen=True)
class WindowsHostService:
    """The logon entry that starts the host; ``path`` is shown to the user."""

    path: Path
    label: str
    log_path: Path


def _winreg() -> Any:
    # Type checks run for Linux, where winreg has no attributes; load it by name.
    return importlib.import_module("winreg")


class RunKey:
    """The current user's ``Run`` key; tests replace :data:`_RUN_KEY` with a fake."""

    def get(self, name: str) -> str | None:
        winreg = _winreg()

        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY_PATH) as key:
                return str(winreg.QueryValueEx(key, name)[0])
        except FileNotFoundError:
            return None

    def set(self, name: str, command: str) -> None:
        winreg = _winreg()

        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY_PATH) as key:
            winreg.SetValueEx(key, name, 0, winreg.REG_SZ, command)

    def delete(self, name: str) -> None:
        winreg = _winreg()

        try:
            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER, RUN_KEY_PATH, 0, winreg.KEY_SET_VALUE
            ) as key:
                winreg.DeleteValue(key, name)
        except FileNotFoundError:
            pass


_RUN_KEY = RunKey()


def is_windows() -> bool:
    """Return whether the host service runs through the Windows backend.

    Matches upstream's ``platform.system()`` dispatch, on a real Windows interpreter only.
    """
    return sys.platform == "win32" and platform.system() == "Windows"


def _service() -> WindowsHostService:
    return WindowsHostService(
        path=Path(f"HKCU\\{RUN_KEY_PATH}\\{RUN_VALUE_NAME}"),
        label=RUN_VALUE_NAME,
        log_path=data_dir() / "logs" / "host" / "service.log",
    )


def _python(name: str) -> Path:
    """Return interpreter *name* next to the running one (``pythonw`` runs the launcher)."""
    return Path(sys.executable).with_name(name)


def _mode_args(server_url: str | None) -> list[str]:
    return ["--server", server_url] if server_url else ["--local"]


def logon_command(server_url: str | None) -> str:
    """Return the ``Run`` key command: a windowless launcher that starts the host and exits."""
    launcher = _python("pythonw.exe")
    executable = launcher if launcher.exists() else Path(sys.executable)
    return subprocess.list2cmdline(
        [str(executable), "-P", "-m", ENTRY_MODULE, *_mode_args(server_url)]
    )


def host_command(server_url: str | None) -> list[str]:
    """Return the host command: upstream's service entry, on the console interpreter.

    ``-X utf8`` matches the UTF-8 mode the ``omni`` CLI re-runs itself with.
    """
    console = _python("python.exe")
    executable = console if console.exists() else Path(sys.executable)
    return [
        str(executable),
        "-X",
        "utf8",
        "-P",
        "-m",
        HOST_ENTRY_MODULE,
        *_mode_args(server_url),
    ]


def start_hidden_host(
    server_url: str | None, environment: Mapping[str, str] | None = None
) -> None:
    """Start the host with a hidden console, as the desktop app does, and return.

    The host's children (runners, psmux, shells, harness CLIs) inherit that hidden console;
    a host without any console would give each of them a window of its own.
    """
    log_path = _service().log_path
    log_path.parent.mkdir(parents=True, exist_ok=True)
    flags = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP  # type: ignore[attr-defined]
    with open(log_path, "ab") as log:
        subprocess.Popen(
            host_command(server_url),
            env=None if environment is None else dict(environment),
            creationflags=flags,
            close_fds=True,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=log,
        )


def _stop_running_hosts() -> None:
    """Stop hosts this service started (launcher or service entry), with their children.

    Hosts started by the desktop app or by hand run ``host --server`` and are left alone.
    """
    import psutil

    own_pid = os.getpid()
    victims: list[psutil.Process] = []
    for proc in psutil.process_iter(["pid", "cmdline"]):
        cmdline = proc.info["cmdline"] or []
        if proc.info["pid"] != own_pid and (
            ENTRY_MODULE in cmdline or HOST_ENTRY_MODULE in cmdline
        ):
            victims.append(proc)
            with contextlib.suppress(psutil.Error):
                victims.extend(proc.children(recursive=True))
    for proc in victims:
        with contextlib.suppress(psutil.Error):
            proc.terminate()
    _, alive = psutil.wait_procs(victims, timeout=_STOP_TIMEOUT_SECONDS)
    for proc in alive:
        with contextlib.suppress(psutil.Error):
            proc.kill()


def _error(message: str) -> Exception:
    from omnigent.host.service import HostServiceError

    return HostServiceError(message)


def validate(server_url: str | None, *, environment: Mapping[str, str]) -> None:  # noqa: ARG001
    """Raise if the logon entry cannot be defined (no environment is persisted)."""
    if not Path(sys.executable).exists():
        raise _error(f"Cannot find the Python interpreter {sys.executable!r}.")
    logon_command(server_url)


def enable(server_url: str | None, *, environment: Mapping[str, str]) -> WindowsHostService:
    """Register the host to start at logon and start it now, replacing any earlier entry."""
    command = logon_command(server_url)
    try:
        _RUN_KEY.set(RUN_VALUE_NAME, command)
    except OSError as exc:
        raise _error(f"Cannot write the Windows logon entry: {exc}") from exc
    _stop_running_hosts()
    start_hidden_host(server_url, environment)
    return _service()


def disable() -> WindowsHostService:
    """Remove the logon entry and stop the host it started."""
    try:
        _RUN_KEY.delete(RUN_VALUE_NAME)
    except OSError as exc:
        raise _error(f"Cannot remove the Windows logon entry: {exc}") from exc
    _stop_running_hosts()
    return _service()


def main() -> int:
    """Logon entry: start the hidden host and exit; that host exits if another one runs."""
    parser = argparse.ArgumentParser(description="Omnigent host logon launcher")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--server")
    mode.add_argument("--local", action="store_true")
    args = parser.parse_args()
    start_hidden_host(None if args.local else args.server)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
