"""Which harness CLIs Settings may update, and the registry that knows their newest version."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable

    from omnigent.harness_install_spec import HarnessInstallSpec

NPM_REGISTRY = "npm"
# Ask the package installer of this environment, with the index and constraints it installs from.
PACKAGE_INSTALLER = "installer"
# Package name to lookup, filled by the feature that installs the package.
INSTALLER_LOOKUPS: dict[str, Callable[[float], str]] = {}


@dataclass(frozen=True)
class LatestVersionSource:
    """The registry kind a report names and the package to ask it for."""

    kind: str
    name: str


# The install keys whose installer Settings may run again as an update.
UPDATABLE_INSTALL_KEYS = frozenset(
    {"anthropic", "openai", "pi", "opencode", "qwen", "copilot", "acp:copilot-cli"}
)


def latest_source(spec: HarnessInstallSpec) -> LatestVersionSource | None:
    """Return where to ask for *spec*'s newest version, or ``None`` when nothing is asked."""
    if spec.package is None and spec.binary in INSTALLER_LOOKUPS:
        return LatestVersionSource(PACKAGE_INSTALLER, spec.binary)
    if spec.package is None or spec.package.rfind("@") > 0:
        return None
    return LatestVersionSource(NPM_REGISTRY, spec.package)
