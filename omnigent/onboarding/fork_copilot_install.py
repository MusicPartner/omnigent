"""Fork install specs for the two Copilot harnesses, installable from the web.

Registered through ``omnigent/_fork/copilot_harness_install.py``. Two harnesses:

- ``copilot``: the Copilot SDK 2, the optional ``copilot`` pip extra, with its
  runtime. A leftover legacy ``github-copilot-sdk`` 1.x is never removed here:
  the web install and the terminal setup refuse with the same uninstall
  instruction.
- ``acp:copilot-cli``: the Copilot CLI behind the ACP agent. On Windows it is
  installed with winget (the same argv as the prerequisite check); elsewhere it
  stays a manual install. The agent needs no ``acp:`` config block: a host without
  one uses :func:`default_copilot_cli_agent`, and an entry in the config wins.
"""

from __future__ import annotations

import importlib
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Any

from omnigent import _platform
from omnigent._platform import resolve_cli_binary
from omnigent.harness_availability import HARNESS_BINARY_MISSING
from omnigent.harness_install_spec import HarnessInstallSpec
from omnigent.onboarding.copilot_auth import copilot_install_command, copilot_sdk_installed
from omnigent.onboarding.copilot_sdk_distribution import (
    COPILOT_LEGACY_DISTRIBUTION,
    COPILOT_SDK_DISTRIBUTION,
    copilot_legacy_sdk_installed,
    dist_version,
)

if TYPE_CHECKING:
    from omnigent.onboarding.acp_auth import AcpAgentEntry
    from omnigent.onboarding.harness_install import HarnessInstallResult

# Harness ids and install keys. ``copilot`` is also the SDK key in harness_install.
COPILOT_SDK_KEY = "copilot"
COPILOT_CLI_KEY = "acp:copilot-cli"
COPILOT_CLI_SLUG = COPILOT_CLI_KEY.removeprefix("acp:")

_COPILOT_CLI_BINARY = "copilot"
# VS Code puts a launcher named copilot here; it only starts a CLI installed elsewhere.
_VSCODE_LAUNCHER_DIR = "copilot-shim"
_COPILOT_CLI_WINGET_ID = "GitHub.Copilot"
_COPILOT_CLI_MANUAL_HINT = (
    "install the GitHub Copilot CLI from https://github.com/github/copilot-cli"
)
# Both subprocesses must finish inside the server's 420 s reply window.
_WEB_INSTALL_TIMEOUT_S = 300.0
_WEB_RUNTIME_TIMEOUT_S = 100.0
# download_cli reuses the pinned runtime cache and adds the copilot.exe entry the readiness
# check needs; `-m copilot download-runtime` caches only the runtime.
_RUNTIME_COMMAND = [
    sys.executable,
    "-P",
    "-c",
    "from copilot._cli_download import download_cli; download_cli()",
]
_WEB_INSTALL_LOCK = threading.Lock()


def legacy_sdk_refusal() -> str | None:
    """Return what to do about a leftover legacy SDK before an install, if there is one."""
    if not copilot_legacy_sdk_installed():
        return None
    # The extra install would leave the legacy package beside SDK 2, so offer no install.
    return f"Run `pip uninstall {COPILOT_LEGACY_DISTRIBUTION}` first, then reinstall"


def cache_copilot_runtime() -> None:
    """Download the SDK 2 runtime now so the first turn does not wait on it.

    Best effort: a failed download (offline, proxy) is retried by the SDK on the
    first turn, so failures are ignored here. ``-P`` keeps a ``copilot/`` folder in
    the current directory from shadowing the installed package.
    """
    try:
        subprocess.run(_RUNTIME_COMMAND, check=False, timeout=600)
    except (OSError, subprocess.TimeoutExpired):
        return


def copilot_sdk_install_spec() -> HarnessInstallSpec:
    """Return the install spec for the Copilot SDK extra.

    :returns: A spec whose ``install_command`` is the extra install argv. The
        ``binary`` is a distribution name, not a PATH command, so presence comes
        from :func:`copilot_sdk_is_installed`.
    """
    return HarnessInstallSpec(
        "Copilot SDK",
        # A distribution name; the spec's binary is never resolved on PATH.
        COPILOT_SDK_DISTRIBUTION,
        package=None,
        install_command=tuple(copilot_install_command()),
    )


def copilot_cli_install_spec() -> HarnessInstallSpec:
    """Return the install spec for the Copilot CLI behind ``acp:copilot-cli``.

    :returns: On Windows, a winget install command; elsewhere, a spec with only a
        manual install hint, so the web never offers an install it cannot run.
    """
    if _platform.IS_WINDOWS:
        from omnigent.windows_prerequisites import winget_argv

        return HarnessInstallSpec(
            "GitHub Copilot CLI",
            _COPILOT_CLI_BINARY,
            package=None,
            install_command=tuple(winget_argv("install", _COPILOT_CLI_WINGET_ID)),
            install_hint=f"winget install {_COPILOT_CLI_WINGET_ID}",
        )
    return HarnessInstallSpec(
        "GitHub Copilot CLI",
        _COPILOT_CLI_BINARY,
        package=None,
        install_hint=_COPILOT_CLI_MANUAL_HINT,
    )


def fork_install_specs() -> dict[str, HarnessInstallSpec]:
    """Return the Copilot install specs keyed by install key."""
    return {
        COPILOT_SDK_KEY: copilot_sdk_install_spec(),
        COPILOT_CLI_KEY: copilot_cli_install_spec(),
    }


def fork_name_to_key() -> dict[str, str]:
    """Map the Copilot CLI harness id to its install key, so readiness gates on its binary."""
    return {COPILOT_CLI_KEY: COPILOT_CLI_KEY}


def _which_copilot(name: str, path: str | None) -> str | None:
    """Look *name* up on ``PATH``, or on *path*, past VS Code's launcher."""
    found = shutil.which(name) if path is None else shutil.which(name, path=path)
    if found is None or Path(found).parent.name.lower() != _VSCODE_LAUNCHER_DIR:
        return found
    search = os.environ.get("PATH", os.defpath) if path is None else path
    folders = [f for f in search.split(os.pathsep) if Path(f).name.lower() != _VSCODE_LAUNCHER_DIR]
    return shutil.which(name, path=os.pathsep.join(folders))


def copilot_cli_path(path: str | None = None) -> str | None:
    """Return the installed Copilot CLI, or ``None``; VS Code's launcher is not one.

    :param path: Search path to use instead of this process's ``PATH``.
    """
    return resolve_cli_binary(_COPILOT_CLI_BINARY, which=lambda name: _which_copilot(name, path))


def default_copilot_cli_agent() -> AcpAgentEntry:
    """Return the Copilot CLI agent of a host whose config names none.

    The command carries the resolved path, because an install made while the host
    runs is not on its ``PATH`` yet.
    """
    from omnigent.native.shell import shell_join
    from omnigent.onboarding.acp_auth import AcpAgentEntry

    return AcpAgentEntry(
        slug=COPILOT_CLI_SLUG,
        name="Copilot-ACP",
        command=shell_join([copilot_cli_path() or _COPILOT_CLI_BINARY, "--acp"]),
        workspace_file_mentions=True,
    )


def configured_copilot_cli_agent() -> AcpAgentEntry | None:
    """Return the config's own Copilot CLI entry, or ``None``."""
    from omnigent.onboarding.acp_auth import acp_agents

    return next((agent for agent in acp_agents() if agent.slug == COPILOT_CLI_SLUG), None)


def offers_copilot_cli() -> bool:
    """Whether a host without a config entry reports the agent: it has or can install the CLI."""
    return _platform.IS_WINDOWS or copilot_cli_path() is not None


def copilot_cli_is_ready() -> bool:
    """Whether the Copilot CLI agent can start: its configured program, else the CLI, exists.

    A config block that cannot be read counts as not ready, as upstream treats it.
    """
    from omnigent.native.shell import split_command

    try:
        agent = configured_copilot_cli_agent()
        argv = split_command(agent.command, windows=_platform.IS_WINDOWS) if agent else []
    except ValueError:
        return False
    if argv and argv[0] != _COPILOT_CLI_BINARY:
        return resolve_cli_binary(argv[0]) is not None
    return copilot_cli_path() is not None


def fork_readiness(harnesses: dict[str, Any]) -> dict[str, Any]:
    """Report the Copilot CLI agent on every host that can have it, and missing runtimes."""
    if COPILOT_CLI_KEY in harnesses or offers_copilot_cli():
        ready = copilot_cli_is_ready()
        harnesses = {**harnesses, COPILOT_CLI_KEY: ready or HARNESS_BINARY_MISSING}
        if ready and "acp" in harnesses:
            harnesses["acp"] = True
    if harnesses.get(COPILOT_SDK_KEY) is True and not copilot_sdk_is_installed():
        harnesses = {**harnesses, COPILOT_SDK_KEY: HARNESS_BINARY_MISSING}
    return harnesses


def fork_installable_harnesses() -> frozenset[str]:
    """Return the Copilot harness ids the server allowlist accepts.

    The server may run on another platform than the host, so the CLI is always
    listed; the host's :func:`fork_install_key` refuses it off Windows.
    """
    return frozenset({COPILOT_SDK_KEY, COPILOT_CLI_KEY})


def fork_install_key(harness: str) -> str | None:
    """Return the host install key for a Copilot harness id it can install, else ``None``."""
    if harness == COPILOT_SDK_KEY:
        return COPILOT_SDK_KEY
    if harness == COPILOT_CLI_KEY and _platform.IS_WINDOWS:
        return COPILOT_CLI_KEY
    return None


def copilot_sdk_is_installed() -> bool:
    """Check for a usable SDK and cached runtime without downloading anything."""
    if not copilot_sdk_installed():
        return False
    try:
        from copilot._cli_download import get_cached_cli_path

        return get_cached_cli_path() is not None
    except (ImportError, OSError):
        return False


def copilot_sdk_version() -> tuple[str | None, None]:
    """Return the installed SDK version, or ``None`` when the SDK is not installed."""
    if not copilot_sdk_installed():
        return None, None
    return dist_version(COPILOT_SDK_DISTRIBUTION), None


def _install_sdk_extra() -> bool:
    """Run the extra install within the web's time limit; return whether the SDK is present."""
    try:
        subprocess.run(copilot_install_command(), check=False, timeout=_WEB_INSTALL_TIMEOUT_S)
    except (OSError, subprocess.TimeoutExpired):
        return False
    importlib.invalidate_caches()
    return copilot_sdk_installed()


def install_copilot_sdk_for_host() -> HarnessInstallResult:
    """Install the Copilot SDK extra for a web install request.

    A legacy SDK is never removed. A concurrent install is refused while the
    package and its runtime are being prepared.

    :returns: Success only when the SDK is present and its runtime is cached.
    """
    from omnigent.onboarding.harness_install import HarnessInstallResult

    if refusal := legacy_sdk_refusal():
        return HarnessInstallResult(False, refusal)
    if not _WEB_INSTALL_LOCK.acquire(blocking=False):
        return HarnessInstallResult(False, "the Copilot SDK is already being installed")
    try:
        if copilot_sdk_is_installed():
            return HarnessInstallResult(True, None)
        if not copilot_sdk_installed() and not _install_sdk_extra():
            return HarnessInstallResult(
                False, "installing the Copilot SDK did not complete; see the host log"
            )
        try:
            subprocess.run(
                _RUNTIME_COMMAND,
                check=True,
                timeout=_WEB_RUNTIME_TIMEOUT_S,
            )
        except (OSError, subprocess.SubprocessError):
            return HarnessInstallResult(
                False, "preparing the Copilot runtime did not complete; see the host log"
            )
        if not copilot_sdk_is_installed():
            return HarnessInstallResult(False, "the Copilot runtime is not cached")
        return HarnessInstallResult(True, None)
    finally:
        _WEB_INSTALL_LOCK.release()
