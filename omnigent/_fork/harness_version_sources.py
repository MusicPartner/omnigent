"""Which harness CLIs Settings may update, and the registry that knows their newest version."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from omnigent.harness_install_spec import HarnessInstallSpec

NPM_REGISTRY = "npm"


@dataclass(frozen=True)
class LatestVersionSource:
    """The registry kind a report names and the package to ask it for."""

    kind: str
    name: str


# The install keys whose installer Settings may run again as an update.
UPDATABLE_INSTALL_KEYS = frozenset(
    {"anthropic", "openai", "pi", "opencode", "qwen", "acp:copilot-cli"}
)


def latest_source(spec: HarnessInstallSpec) -> LatestVersionSource | None:
    """Return the npm source of *spec*, or ``None`` for a pinned or missing package."""
    if spec.package is None or spec.package.rfind("@") > 0:
        return None
    return LatestVersionSource(NPM_REGISTRY, spec.package)
