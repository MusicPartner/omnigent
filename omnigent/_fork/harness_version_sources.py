"""Import-safe plugin descriptors for harness version reports."""

from __future__ import annotations

from dataclasses import dataclass

NPM_REGISTRY = "npm"


@dataclass(frozen=True)
class LatestVersionSource:
    """The registry kind a report names and the package to ask it for."""

    kind: str
    name: str
