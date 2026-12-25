"""Shell policies that understand PowerShell, cmd, Windows wrappers and apply_patch."""

from __future__ import annotations

from typing import Any

from omnigent._fork.patches import Patch, register


def _wrappers() -> Any:
    from omnigent.policies import windows_wrappers

    return windows_wrappers


def _blast_radius(original: Any, module: Any) -> Any:  # noqa: ARG001
    return _wrappers().wrap_blast_radius(original)


def _shell_gate(original: Any, module: Any) -> Any:  # noqa: ARG001
    return _wrappers().wrap_shell_gate(original)


def _working_dir_gate(original: Any, module: Any) -> Any:  # noqa: ARG001
    return _wrappers().wrap_working_dir_gate(original)


def _gitlab_gate(original: Any, module: Any) -> Any:  # noqa: ARG001
    return _wrappers().wrap_shell_gate(original, defer_path_heads=True)


def _read_only_os(original: Any, module: Any) -> Any:  # noqa: ARG001
    return _wrappers().wrap_read_only_os(original)


def _worktree_guard(original: Any, module: Any) -> Any:  # noqa: ARG001
    return _wrappers().wrap_worktree_guard(original)


def _ask_on_os_tools(original: Any, module: Any) -> Any:  # noqa: ARG001
    return _wrappers().wrap_ask_on_os_tools(original)


def _shell_alias(original: Any, module: Any) -> Any:  # noqa: ARG001
    return _wrappers().wrap_shell_alias(original)


def _windows_shell_names(original: Any, module: Any) -> Any:  # noqa: ARG001
    from omnigent.policies.windows_shell import WINDOWS_SHELL_TOOLS

    return original | WINDOWS_SHELL_TOOLS


for _module, _attr, _factory, _fingerprint, _reason in (
    (
        "omnigent.policies.builtins.tool_allowlist",
        "_FILE_AND_SHELL_TOOLS",
        _windows_shell_names,
        None,
        "the files and shell group covers the shell tools of Windows hosts",
    ),
    (
        "omnigent.policies.builtins.orchestration",
        "blast_radius",
        _blast_radius,
        "f4cf747889fd108f",
        "classify PowerShell, cmd and Windows wrapper commands; deny disk destruction",
    ),
    (
        "omnigent.policies.builtins.orchestration",
        "worktree_guard",
        _worktree_guard,
        "90cd73cfa4c4eb8e",
        "accept in-tree backslash and absolute paths and gate shell writes",
    ),
    (
        "omnigent.policies.builtins.orchestration",
        "read_only_os",
        _read_only_os,
        "6cf7e35261e97ee3",
        "deny apply_patch run by a shell",
    ),
    (
        "omnigent.policies.builtins.working_dir",
        "block_working_dir_changes",
        _working_dir_gate,
        "d2d9247827c64e70",
        "see Set-Location and Windows wrapper commands; accept Windows allowed_dirs",
    ),
    (
        "omnigent.policies.builtins.github",
        "github_policy",
        _shell_gate,
        "0835f58c912c8e99",
        "see git.exe, gh.exe and Windows wrapper commands",
    ),
    (
        "omnigent.policies.builtins.azure_devops",
        "azure_devops_policy",
        _shell_gate,
        None,
        "see PowerShell, cmd and Windows wrapper forms of git and az commands",
    ),
    (
        "omnigent.policies.builtins.gitlab",
        "gitlab_policy",
        _gitlab_gate,
        "68c12350e68f5196",
        "see git.exe, glab.exe and Windows wrapper commands",
    ),
    (
        "omnigent.policies.builtins.safety",
        "ask_on_os_tools",
        _ask_on_os_tools,
        "9814b302599d54b8",
        "ask for PowerShell-family shells",
    ),
    (
        "omnigent.policies.builtins.cel",
        "cel_policy",
        _shell_alias,
        "66f090c5ac1fd210",
        "judge PowerShell and Codex shell calls as Bash too",
    ),
    (
        "omnigent.policies.builtins.risk_score",
        "risk_score_policy",
        _shell_alias,
        "3c8cd2160e0c7b43",
        "score PowerShell and Codex shell calls as Bash too",
    ),
):
    register(Patch(_module, _attr, _factory, _fingerprint, _reason))
