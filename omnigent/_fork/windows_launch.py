"""Windows launcher wrappers for the sandbox and the Claude SDK executor."""

# ruff: noqa: ARG001

from __future__ import annotations

from typing import Any

from omnigent._fork.patches import Patch, register
from omnigent.runtime.launch_contributions import (
    LaunchContribution,
    LaunchContributor,
    LaunchRequest,
    LaunchStage,
    register_launch_contributor,
)


def _exec_launcher(original: Any, module: Any) -> Any:
    from omnigent.inner import windows_sandbox_launcher

    return windows_sandbox_launcher.wrap_exec_launcher(original)


def _jobobject_resolve(original: Any, module: Any) -> Any:
    from omnigent.inner import windows_sandbox_policy

    return windows_sandbox_policy.wrap_resolve(original)


def _find_system_claude(original: Any, module: Any) -> Any:
    from omnigent.inner import windows_claude_sdk

    return windows_claude_sdk.prefer_native_claude(original)


def _powershell_contribution(request: LaunchRequest) -> LaunchContribution | None:
    from omnigent.inner import windows_powershell

    return windows_powershell.launch_contribution(request)


register_launch_contributor(
    LaunchContributor(
        "windows",
        600,
        frozenset({LaunchStage.AGENT_PROCESS, LaunchStage.NATIVE_LAUNCH}),
        _powershell_contribution,
    )
)

register(
    Patch(
        "omnigent.inner.sandbox",
        "create_exec_launcher",
        _exec_launcher,
        "f06bf64a30fbc5ae",
        "re-emit the exec launcher so CreateProcess can run it",
    )
)
register(
    Patch(
        "omnigent.inner.windows_jobobject_sandbox",
        "WindowsJobObjectSandboxBackend.resolve",
        _jobobject_resolve,
        "53e7297f6bf05194",
        "refuse network, egress and credential-proxy policy a Job Object cannot enforce",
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


def _claude_model_access_os(original: Any, module: Any) -> Any:
    from omnigent.inner import windows_claude_model_access

    return windows_claude_model_access.proxy_os(original)


register(
    Patch(
        "omnigent.inner.claude_model_access",
        "os",
        _claude_model_access_os,
        None,  # module proxy; its call site is pinned in tests/test_fork_patch_guards.py
        "define the POSIX-only open flags so the OAuth credential file reads on Windows",
    )
)
