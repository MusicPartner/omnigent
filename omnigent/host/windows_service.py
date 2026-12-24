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
from typing import Any, Literal

from omnigent.native.shell import split_command
from omnigent.process_logging import data_dir

RUN_KEY_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
# Task Manager's Startup apps switch: a user's on/off choice for each Run value.
STARTUP_APPROVED_RUN_KEY_PATH = (
    r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run"
)
RUN_VALUE_NAME = "OmnigentHost"
ENTRY_MODULE = "omnigent.host.windows_service"
HOST_ENTRY_MODULE = "omnigent.host.service_entry"
# Windowless launcher shipped beside pythonw.exe; older installs only have pythonw.exe.
_LAUNCHER_NAMES = ("omnigent-host.exe", "pythonw.exe")
# Approval value: an even first byte (0x02, 0x06) is on, an odd one (0x03, 0x07) is off;
# the other 11 bytes are a FILETIME.
_STARTUP_ENABLED = b"\x02" + bytes(11)

AutostartState = Literal["on", "off", "not_set_up", "broken"]


@dataclass(frozen=True)
class WindowsHostService:
    """The logon entry that starts the host; ``path`` is shown to the user."""

    path: Path
    label: str
    log_path: Path
    # True when enabling turned autostart back on in Startup apps.
    reenabled_in_startup_apps: bool = False


def _winreg() -> Any:
    # Type checks run for Linux, where winreg has no attributes; load it by name.
    return importlib.import_module("winreg")


class RunKey:
    """The current user's ``Run`` key and its Startup apps approvals.

    Tests replace :data:`_RUN_KEY` with a fake that has the same methods.
    """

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
        _delete_value(RUN_KEY_PATH, name)

    def get_approval(self, name: str) -> bytes | None:
        winreg = _winreg()

        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, STARTUP_APPROVED_RUN_KEY_PATH) as key:
                value = winreg.QueryValueEx(key, name)[0]
        except FileNotFoundError:
            return None
        # Only REG_BINARY is an approval; bytes(5) of a REG_DWORD would read as 5 zero bytes.
        return value if isinstance(value, bytes) else None

    def set_approval(self, name: str, state: bytes) -> None:
        winreg = _winreg()

        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, STARTUP_APPROVED_RUN_KEY_PATH) as key:
            winreg.SetValueEx(key, name, 0, winreg.REG_BINARY, state)

    def delete_approval(self, name: str) -> None:
        _delete_value(STARTUP_APPROVED_RUN_KEY_PATH, name)


def _delete_value(key_path: str, name: str) -> None:
    winreg = _winreg()

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path, 0, winreg.KEY_SET_VALUE) as key:
            winreg.DeleteValue(key, name)
    except FileNotFoundError:
        pass


_RUN_KEY = RunKey()


def _startup_disabled(approval: bytes | None) -> bool:
    """Return whether Startup apps shows the Run entry as turned off."""
    return bool(approval) and approval[0] & 1 == 1


def is_windows() -> bool:
    """Return whether the host service runs through the Windows backend.

    Matches upstream's ``platform.system()`` dispatch, on a real Windows interpreter only.
    """
    return sys.platform == "win32" and platform.system() == "Windows"


def _service(*, reenabled_in_startup_apps: bool = False) -> WindowsHostService:
    return WindowsHostService(
        path=Path(f"HKCU\\{RUN_KEY_PATH}\\{RUN_VALUE_NAME}"),
        label=RUN_VALUE_NAME,
        log_path=data_dir() / "logs" / "host" / "service.log",
        reenabled_in_startup_apps=reenabled_in_startup_apps,
    )


def _python(name: str) -> Path:
    """Return interpreter *name* next to the running one (``pythonw`` runs the launcher)."""
    return Path(sys.executable).with_name(name)


def _mode_args(server_url: str | None) -> list[str]:
    return ["--server", server_url] if server_url else ["--local"]


def logon_command(server_url: str | None) -> str:
    """Return the ``Run`` key command: a windowless launcher that starts the host and exits."""
    launcher = next(
        (path for path in map(_python, _LAUNCHER_NAMES) if path.exists()),
        Path(sys.executable),
    )
    return subprocess.list2cmdline(
        [str(launcher), "-P", "-m", ENTRY_MODULE, *_mode_args(server_url)]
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
    They are asked first, so that runners close their terminals: psmux is no child of theirs.
    """
    import psutil

    from omnigent.inner.windows_process_shutdown import stop_processes

    own_pid = os.getpid()
    hosts = [
        proc
        for proc in psutil.process_iter(["pid", "cmdline"])
        if proc.info["pid"] != own_pid
        and not {ENTRY_MODULE, HOST_ENTRY_MODULE}.isdisjoint(proc.info["cmdline"] or [])
    ]
    stop_processes(hosts)


def _error(message: str) -> Exception:
    from omnigent.host.service import HostServiceError

    return HostServiceError(message)


def validate(server_url: str | None, *, environment: Mapping[str, str]) -> None:  # noqa: ARG001
    """Raise if the logon entry cannot be defined (no environment is persisted)."""
    if not Path(sys.executable).exists():
        raise _error(f"Cannot find the Python interpreter {sys.executable!r}.")
    logon_command(server_url)


def autostart_state() -> AutostartState:
    """Return whether the logon entry exists, can start and is left on by Startup apps."""
    command = _RUN_KEY.get(RUN_VALUE_NAME)
    if command is None:
        return "not_set_up"
    if _startup_disabled(_RUN_KEY.get_approval(RUN_VALUE_NAME)):
        return "off"
    if not Path(split_command(command, windows=True)[0]).exists():
        return "broken"
    return "on"


def autostart_summary() -> str:
    """Return the one-line autostart state for ``omni host status``."""
    state = autostart_state()
    if state == "on":
        return "Autostart: on; the host starts at Windows logon."
    if state == "off":
        return (
            "Autostart: off in Windows Startup apps. Turn it on in Task Manager > "
            "Startup apps, or run omni host enable."
        )
    if state == "broken":
        return (
            "Autostart: broken; the program it starts no longer exists. "
            "Run omni host enable to set it up again."
        )
    return "Autostart: not set up. Run omni host enable to start the host at Windows logon."


def enable(server_url: str | None, *, environment: Mapping[str, str]) -> WindowsHostService:
    """Register the host to start at logon and start it now, replacing any earlier entry."""
    command = logon_command(server_url)
    try:
        _RUN_KEY.set(RUN_VALUE_NAME, command)
        reenabled = _turn_on_in_startup_apps()
    except OSError as exc:
        raise _error(f"Cannot write the Windows logon entry: {exc}") from exc
    _stop_running_hosts()
    start_hidden_host(server_url, environment)
    return _service(reenabled_in_startup_apps=reenabled)


def _turn_on_in_startup_apps() -> bool:
    """Turn the entry on in Startup apps if the user turned it off; return whether it changed."""
    if not _startup_disabled(_RUN_KEY.get_approval(RUN_VALUE_NAME)):
        return False
    _RUN_KEY.set_approval(RUN_VALUE_NAME, _STARTUP_ENABLED)
    return True


def disable() -> WindowsHostService:
    """Remove the logon entry and its Startup apps approval, and stop the host it started."""
    try:
        _RUN_KEY.delete(RUN_VALUE_NAME)
        _RUN_KEY.delete_approval(RUN_VALUE_NAME)
    except OSError as exc:
        raise _error(f"Cannot remove the Windows logon entry: {exc}") from exc
    _stop_running_hosts()
    return _service()


def _refresh_logon_entry(server_url: str | None) -> None:
    """Rewrite a stored entry that names another command, such as an old pythonw.exe one.

    A missing entry stays missing: the user removed it, so logon must not bring it back.
    """
    # A failed rewrite must not stop the host from starting.
    with contextlib.suppress(OSError):
        stored = _RUN_KEY.get(RUN_VALUE_NAME)
        command = logon_command(server_url)
        if stored is not None and stored != command:
            _RUN_KEY.set(RUN_VALUE_NAME, command)


def main() -> int:
    """Logon entry: start the hidden host and exit; that host exits if another one runs."""
    parser = argparse.ArgumentParser(description="Omnigent host logon launcher")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--server")
    mode.add_argument("--local", action="store_true")
    args = parser.parse_args()
    server_url = None if args.local else args.server
    _refresh_logon_entry(server_url)
    start_hidden_host(server_url)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
