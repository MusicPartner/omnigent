"""Which Copilot SDK package is installed: SDK 2, a leftover SDK 1.x, or both (fork feature)."""

from __future__ import annotations

import importlib.metadata

COPILOT_SDK_DISTRIBUTION = "microsoft-copilot-sdk"
# The SDK 1.x distribution. It ships the same ``copilot`` package as SDK 2, and the
# extra install does not remove it, so setup must ask the user to uninstall it.
COPILOT_LEGACY_DISTRIBUTION = "github-copilot-sdk"


def dist_version(name: str) -> str | None:
    """Return the installed version of distribution ``name``, or ``None``."""
    try:
        return importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        return None


def copilot_legacy_sdk_installed() -> bool:
    """Return whether the legacy ``github-copilot-sdk`` 1.x distribution is installed."""
    return dist_version(COPILOT_LEGACY_DISTRIBUTION) is not None


def copilot_sdk2_is_the_only_sdk() -> bool:
    """Return whether SDK 2 is installed without the legacy package.

    Both distributions provide ``copilot``, so an importable package proves neither
    version, and a legacy install beside SDK 2 may have overwritten shared files.
    """
    sdk_version = dist_version(COPILOT_SDK_DISTRIBUTION)
    if sdk_version is None or sdk_version.split(".", 1)[0] != "2":
        return False
    return not copilot_legacy_sdk_installed()
