"""Fork install specs for the two Copilot harnesses, installable from the web.

Registered through ``omnigent/_fork/copilot_harness_install.py``. Two harnesses:

- ``copilot``: the Copilot SDK, the optional ``copilot`` pip extra. Installed
  by :func:`~omnigent.onboarding.copilot_auth.install_copilot_sdk`, which also
  downloads the runtime. A leftover legacy ``github-copilot-sdk`` is never
  removed here: the install refuses with the same uninstall instruction the
  terminal setup shows.
- ``acp:copilot-cli``: the Copilot CLI behind the ACP agent. On Windows it is
  installed with winget (the same argv as the prerequisite check); elsewhere it
  stays a manual install.
"""

from __future__ import annotations

import subprocess
import sys
import threading
from typing import TYPE_CHECKING, Any

from omnigent import _platform
from omnigent._platform import resolve_cli_binary
from omnigent.harness_availability import HARNESS_BINARY_MISSING
from omnigent.harness_install_spec import HarnessInstallSpec
from omnigent.onboarding.copilot_auth import (
    COPILOT_LEGACY_DISTRIBUTION,
    copilot_install_command,
    copilot_legacy_sdk_installed,
    copilot_sdk_installed,
    install_copilot_sdk,
)

if TYPE_CHECKING:
    from omnigent.onboarding.harness_install import HarnessInstallResult

# Harness ids and install keys. ``copilot`` is also the SDK key in harness_install.
COPILOT_SDK_KEY = "copilot"
COPILOT_CLI_KEY = "acp:copilot-cli"

# Distribution name of the SDK; the spec's binary is never resolved on PATH.
_COPILOT_SDK_DISTRIBUTION = "microsoft-copilot-sdk"
_COPILOT_CLI_BINARY = "copilot"
_COPILOT_CLI_WINGET_ID = "GitHub.Copilot"
_COPILOT_CLI_MANUAL_HINT = (
    "install the GitHub Copilot CLI from https://github.com/github/copilot-cli"
)
# Both subprocesses must finish inside the server's 420 s reply window.
_WEB_INSTALL_TIMEOUT_S = 300.0
_WEB_RUNTIME_TIMEOUT_S = 100.0
_RUNTIME_COMMAND = [
    sys.executable,
    "-P",
    "-c",
    "from copilot._cli_download import download_cli; download_cli()",
]
_WEB_INSTALL_LOCK = threading.Lock()


def copilot_sdk_install_spec() -> HarnessInstallSpec:
    """Return the install spec for the Copilot SDK extra.

    :returns: A spec whose ``install_command`` is the extra install argv. The
        ``binary`` is a distribution name, not a PATH command, so presence comes
        from :func:`copilot_sdk_is_installed`.
    """
    return HarnessInstallSpec(
        "Copilot SDK",
        _COPILOT_SDK_DISTRIBUTION,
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


def fork_readiness(harnesses: dict[str, Any]) -> dict[str, Any]:
    """Mark configured Copilot harnesses whose local runtime is missing."""
    if harnesses.get(COPILOT_CLI_KEY) is True and resolve_cli_binary(_COPILOT_CLI_BINARY) is None:
        harnesses = {**harnesses, COPILOT_CLI_KEY: HARNESS_BINARY_MISSING}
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
    from omnigent.onboarding.copilot_auth import _dist_version

    if not copilot_sdk_installed():
        return None, None
    return _dist_version(_COPILOT_SDK_DISTRIBUTION), None


def install_copilot_sdk_for_host() -> HarnessInstallResult:
    """Install the Copilot SDK extra for a web install request.

    A legacy SDK is never removed. A concurrent install is refused while the
    package and its runtime are being prepared.

    :returns: Success only when the SDK is present and its runtime is cached.
    """
    from omnigent.onboarding.harness_install import HarnessInstallResult

    if copilot_legacy_sdk_installed():
        return HarnessInstallResult(
            False,
            f"Run `pip uninstall {COPILOT_LEGACY_DISTRIBUTION}` first, then reinstall",
        )
    if not _WEB_INSTALL_LOCK.acquire(blocking=False):
        return HarnessInstallResult(False, "the Copilot SDK is already being installed")
    try:
        if copilot_sdk_is_installed():
            return HarnessInstallResult(True, None)
        if not copilot_sdk_installed() and not install_copilot_sdk(
            _WEB_INSTALL_TIMEOUT_S, cache_runtime=False
        ):
            return HarnessInstallResult(
                False, "installing the Copilot SDK did not complete; see the host log"
            )
        # download_cli reuses the pinned runtime cache and adds the copilot.exe entry the
        # readiness gate needs; `-m copilot download-runtime` caches only the runtime.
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
