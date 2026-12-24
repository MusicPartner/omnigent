"""Cursor native-harness patches for Windows."""

# ruff: noqa: ARG001

from __future__ import annotations

import sys
from typing import Any

from omnigent._fork.patches import Patch, register, replaces_upstream

_CURSOR_BRIDGE = "omnigent.harnesses.cursor_native.bridge"


def _cursor_hooks_config(original: Any, module: Any) -> Any:
    def build_hooks_config(
        bridge_dir: Any, *, python_executable: str | None = None, **kwargs: Any
    ) -> Any:
        from omnigent.native.shell import shell_join

        config = original(bridge_dir, python_executable=python_executable, **kwargs)
        python = python_executable or sys.executable
        argv = [
            python,
            "-I",
            "-m",
            module._USAGE_HOOK_MODULE,
            "record-usage",
            "--bridge-dir",
            str(bridge_dir),
        ]
        config["hooks"]["stop"][0]["command"] = shell_join(argv)
        return config

    return build_hooks_config


@replaces_upstream
def _cursor_project_key(original: Any, module: Any) -> Any:
    def cursor_project_key(workspace: Any) -> str:
        return str(workspace).strip("/\\").replace("\\", "-").replace("/", "-") or "root"

    return cursor_project_key


register(
    Patch(
        _CURSOR_BRIDGE,
        "build_hooks_config",
        _cursor_hooks_config,
        "43dd004bbf6d6076",
        "usage hook command quoted with the Windows-safe shell join",
    )
)
register(
    Patch(
        _CURSOR_BRIDGE,
        "cursor_project_key",
        _cursor_project_key,
        "398a0839c47dd596",
        "project-state key also splits on Windows backslashes",
    )
)
