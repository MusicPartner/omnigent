"""Pi host skill discovery on Windows: find the Pi package behind the npm ``pi.CMD`` shim."""

# ruff: noqa: ARG001

from __future__ import annotations

from typing import Any

from omnigent._fork.patches import Patch, register

_MODULE = "omnigent.spec.pi_skill_sources"


def _resolve_pi_dist_dir(original: Any, module: Any) -> Any:
    from omnigent._platform import IS_WINDOWS

    if not IS_WINDOWS:
        return original
    from omnigent.inner import windows_pi

    return windows_pi.wrap_pi_dist_dir_resolver(original)


register(
    Patch(
        _MODULE,
        "_resolve_pi_dist_dir",
        _resolve_pi_dist_dir,
        "90d629e1627b36dd",
        "find Pi's dist/ from the npm pi.CMD shim, which has no dist parent on Windows",
    )
)
