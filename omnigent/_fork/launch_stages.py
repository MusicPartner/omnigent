"""Compose the runner's harness spawn environment from registered launch contributors.

Each feature registers its own contributor (``omnigent.runtime.launch_contributions``);
this topic owns the one wrapper at the spawn-environment key, so no feature composes
another's wrapper.
"""

# ruff: noqa: ARG001

from __future__ import annotations

from typing import Any

from omnigent._fork.patches import Patch, register


def _spawn_env(original: Any, module: Any) -> Any:
    from omnigent.runtime import launch_contributions

    return launch_contributions.wrap_build_spawn_env(original)


register(
    Patch(
        "omnigent.runner.app",
        "_build_spawn_env_from_spec",
        _spawn_env,
        "ff460da9063fc45b",
        "add each feature's contribution to a harness worker's spawn environment, in order",
    )
)
