"""Windows launcher wrappers for the sandbox and the Claude SDK executor."""

# ruff: noqa: ARG001

from __future__ import annotations

from typing import Any

from omnigent._fork.patches import Patch, register


def _exec_launcher(original: Any, module: Any) -> Any:
    from omnigent.inner import windows_sandbox_launcher

    return windows_sandbox_launcher.wrap_exec_launcher(original)


def _find_system_claude(original: Any, module: Any) -> Any:
    from omnigent.inner import windows_claude_sdk

    return windows_claude_sdk.prefer_native_claude(original)


register(
    Patch(
        "omnigent.inner.sandbox",
        "create_exec_launcher",
        _exec_launcher,
        "74871acbd231d9f1",
        "re-emit the exec launcher so CreateProcess can run it",
    )
)
register(
    Patch(
        "omnigent.inner.claude_sdk_executor",
        "_find_system_claude",
        _find_system_claude,
        "048f5323f36510a0",
        "prefer a native claude.exe over npm shims",
    )
)
