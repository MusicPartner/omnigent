"""Import-safe plugin descriptors for harness version reports."""

from __future__ import annotations

from dataclasses import dataclass

NPM_REGISTRY = "npm"
PYPI_PROJECT = "pypi"
GITHUB_RELEASE = "github-release"


@dataclass(frozen=True)
class LatestVersionSource:
    """The latest-version source kind and its npm, PyPI or GitHub name."""

    kind: str
    name: str


@dataclass(frozen=True)
class HarnessVersionSource:
    """Report a Python distribution without exposing a CLI update action."""

    display: str
    distribution: str | None = None
    latest: LatestVersionSource | None = None
