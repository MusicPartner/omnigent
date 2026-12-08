"""The ``omni features`` command for a host's runner release flags."""

# ruff: noqa: ARG001

from __future__ import annotations

from typing import Any

from omnigent._fork.patches import Patch, register


def _features_command(original: Any, module: Any) -> Any:
    from omnigent import features_cli

    return features_cli.register_command(module.cli)


register(
    Patch(
        "omnigent.cli",
        "features_command",
        _features_command,
        None,
        "register `omni features` on the root command group",
        create=True,
    )
)
