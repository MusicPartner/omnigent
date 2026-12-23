"""Windows harness launch and shell dialect: the one place that registers them.

Public API: ``prepare_native_powershell_env`` and ``launch_contribution`` in
:mod:`omnigent.inner.windows_powershell`, and ``WindowsShellDialect`` in
:mod:`omnigent.inner.windows_tool_dialect`. The wrappers registered here are internal.
"""

# ruff: noqa: ARG001

from __future__ import annotations

from typing import Any

from omnigent._fork.patches import Patch, register
from omnigent.inner.windows_tool_dialect import WindowsShellDialect
from omnigent.runtime.launch_contributions import (
    LaunchContribution,
    LaunchContributor,
    LaunchRequest,
    LaunchStage,
    register_launch_contributor,
)
from omnigent.runtime.tool_events import register_dialect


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


def _copilot_write_path(original: Any, module: Any) -> Any:
    from omnigent.inner.windows_copilot_policy import wrap_normalize_write_path

    return wrap_normalize_write_path(original, module._PermissionPolicyInputError)


def _acp_windows_path_split(original: Any, module: Any) -> Any:
    from omnigent.native.windows_mux_shim import _ModuleProxy

    def split(command: str, *args: Any, **kwargs: Any) -> list[str]:
        from omnigent import _platform
        from omnigent.native.shell import split_command

        # POSIX-mode splitting would eat the backslashes of a Windows path.
        if _platform.IS_WINDOWS and not args and not kwargs:
            return split_command(command, windows=True)
        return list(original.split(command, *args, **kwargs))

    return _ModuleProxy(original, {"split": split})


register_dialect(WindowsShellDialect())
register(
    Patch(
        "omnigent.inner.copilot_executor",
        "_normalize_copilot_write_path",
        _copilot_write_path,
        "c7aa5df15076cd40",
        "read backslashes in a Copilot write path as Windows separators",
    )
)
register(
    Patch(
        "omnigent.inner.acp_executor",
        "shlex",
        _acp_windows_path_split,
        None,
        "split an ACP agent command without eating a Windows path's backslashes",
    )
)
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


def _force_close_claude_client(original: Any, module: Any) -> Any:
    from omnigent.inner import windows_claude_sdk

    return windows_claude_sdk.wrap_force_close_client(module, original)


register(
    Patch(
        "omnigent.inner.claude_sdk_executor",
        "ClaudeSDKExecutor._force_close_client",
        _force_close_claude_client,
        "273ded499f4d20f5",
        "report a CLI that Omnigent stopped as an expected end, not a fatal SDK error",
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
