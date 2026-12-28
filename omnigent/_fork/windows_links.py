"""Links that need no Developer Mode: junctions and hard links where upstream symlinks."""

from __future__ import annotations

from typing import Any

from omnigent._fork.patches import Patch, register


def _links() -> Any:
    from omnigent.inner import windows_links

    return windows_links


def _orchestrator_skills(original: Any, module: Any) -> Any:  # noqa: ARG001
    return _links().wrap_orchestrator_skills(original)


register(
    Patch(
        "omnigent.runner.native.orchestration",
        "_ensure_orchestrator_skills_in_bundle",
        _orchestrator_skills,
        "d8407a9340851ae9",
        "junction framework skills into the bundle without symlink rights",
    )
)
