"""Start the Omnigent host at Windows logon through the per-user ``Run`` registry key.

No admin rights, no console window (``pythonw``), no secrets in the stored command:
the host reads its credentials from the user's Omnigent config at startup.
"""

from __future__ import annotations

import argparse
import contextlib
import importlib
import os
import platform
import subprocess
import sys
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from omnigent.process_logging import data_dir

RUN_KEY_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_VALUE_NAME = "OmnigentHost"
ENTRY_MODULE = "omnigent.host.windows_service"
# Pause before restarting a host that exited with an error.
RESTART_DELAY_SECONDS = 10.0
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


def _windowless_python() -> str:
    """Return ``pythonw.exe`` next to the running interpreter, so no console opens."""
    candidate = Path(sys.executable).with_name("pythonw.exe")
    return str(candidate if candidate.exists() else sys.executable)


def logon_command(server_url: str | None) -> str:
    """Return the command line stored in the ``Run`` key."""
    mode = ["--server", server_url] if server_url else ["--local"]
    return subprocess.list2cmdline([_windowless_python(), "-P", "-m", ENTRY_MODULE, *mode])


def _start_host(command: str, environment: Mapping[str, str]) -> None:
    flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP  # type: ignore[attr-defined]
    subprocess.Popen(
        command,
        env=dict(environment),
        creationflags=flags,
        close_fds=True,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def _stop_running_hosts() -> None:
    """Stop host processes started by this service, with their runner children."""
    import psutil

    own_pid = os.getpid()
    victims: list[psutil.Process] = []
    for proc in psutil.process_iter(["pid", "cmdline"]):
        if proc.info["pid"] != own_pid and ENTRY_MODULE in (proc.info["cmdline"] or []):
            victims.append(proc)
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
    _start_host(command, environment)
    return _service()


def disable() -> WindowsHostService:
    """Remove the logon entry and stop the host it started."""
    try:
        _RUN_KEY.delete(RUN_VALUE_NAME)
    except OSError as exc:
        raise _error(f"Cannot remove the Windows logon entry: {exc}") from exc
    _stop_running_hosts()
    return _service()


def _redirect_output_to_log() -> None:
    """Send stdout and stderr to the service log; ``pythonw`` has no console."""
    log_path = _service().log_path
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log = open(log_path, "a", buffering=1, encoding="utf-8")  # noqa: SIM115
    os.dup2(log.fileno(), 1)
    os.dup2(log.fileno(), 2)
    sys.stdout = sys.stderr = log


def supervise(run: Callable[[], int], *, sleep: Callable[[float], Any] = time.sleep) -> int:
    """Run the host, restarting it after a failure; a clean exit ends the service."""
    while run() != 0:
        sleep(RESTART_DELAY_SECONDS)
    return 0


def main() -> int:
    """Entry point of the logon-started host."""
    from omnigent.host.service_entry import run

    parser = argparse.ArgumentParser(description="Omnigent host logon service")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--server")
    mode.add_argument("--local", action="store_true")
    args = parser.parse_args()
    server = "" if args.local else args.server
    _redirect_output_to_log()
    return supervise(lambda: run(server))


if __name__ == "__main__":
    raise SystemExit(main())
