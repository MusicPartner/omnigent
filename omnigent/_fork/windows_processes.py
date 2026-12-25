"""Windows process and shell fixes: native shells, auth commands, locks, quoting."""

# ruff: noqa: ARG001

from __future__ import annotations

import sys
from typing import Any

from omnigent._fork.patches import Patch, passthrough, register, replaces_upstream

_PLATFORM = "omnigent._platform"
_CODEX_EXECUTOR = "omnigent.inner.codex_executor"
_PI_AUTH = "omnigent.harnesses.pi_native.auth_command"
_WORKSPACE_RUNNER = "omnigent.host.workspace_git.runner"


def _remove_worktree(original: Any, module: Any) -> Any:
    from omnigent.host import windows_worktree_release

    return windows_worktree_release.wrap_remove_worktree(original)


def _handle_remove_worktree(original: Any, module: Any) -> Any:
    from omnigent.host import windows_worktree_release

    return windows_worktree_release.wrap_handle_remove_worktree(original)


@replaces_upstream
def _owned_popen(original: Any, module: Any) -> Any:
    if sys.platform != "win32":
        return passthrough(original)
    from omnigent.host import windows_owned_process

    return windows_owned_process.OwnedPopen


@replaces_upstream
def _kill_group(original: Any, module: Any) -> Any:
    if sys.platform != "win32":
        return passthrough(original)
    from omnigent.host import windows_owned_process

    return windows_owned_process.kill_job


def _exit_watchers(original: Any, module: Any) -> Any:
    if sys.platform != "win32":
        return original
    from omnigent.host import windows_owned_process

    return windows_owned_process.exit_watchers(original, module)


@replaces_upstream
def _runs_on_this_host(original: Any, module: Any) -> Any:
    if sys.platform != "win32":
        return passthrough(original)
    from omnigent.host import windows_owned_process

    return windows_owned_process.wrap_runs_on_this_host(module)


def _create_worktree(original: Any, module: Any) -> Any:
    from omnigent.host import windows_worktree_create

    return windows_worktree_create.wrap_create_worktree(original, module)


@replaces_upstream
def _normalize_shells(original: Any, module: Any) -> Any:
    from omnigent import windows_interactive_shells as windows_shells

    return windows_shells.wrap_normalize_interactive_shells(original)


@replaces_upstream
def _host_reported_shells(original: Any, module: Any) -> Any:
    from omnigent import windows_interactive_shells as windows_shells

    return windows_shells.normalize_host_reported_shells


@replaces_upstream
def _resolve_shell(original: Any, module: Any) -> Any:
    from omnigent import windows_interactive_shells as windows_shells

    return windows_shells.wrap_resolve_interactive_shell(original)


@replaces_upstream
def _default_shell(original: Any, module: Any) -> Any:
    from omnigent import windows_interactive_shells as windows_shells

    return windows_shells.wrap_default_interactive_shell(original)


@replaces_upstream
def _installed_shells(original: Any, module: Any) -> Any:
    from omnigent import windows_interactive_shells as windows_shells

    return windows_shells.wrap_installed_interactive_shells(original)


# Temp folders, and where build tools, OpenSSH and Git Bash are looked up. Paths, no secrets.
_SESSION_FOLDERS = (
    "TEMP",
    "TMP",
    "PROGRAMFILES",
    "PROGRAMFILES(X86)",
    "PROGRAMW6432",
)
# ``stable_user_id`` names the per-user temp folder from it. A process without it uses the folder
# of "user", so a runner started ahead of time and Claude's hooks would not find each other.
_USER_NAME = "USERNAME"


def _windows_env_passthrough(original: tuple[str, ...], module: Any) -> tuple[str, ...]:
    if not module.IS_WINDOWS:
        return original
    return tuple(dict.fromkeys((*original, *_SESSION_FOLDERS, _USER_NAME)))


def _default_shell_argv(original: Any, module: Any) -> Any:
    from omnigent import windows_exec

    return windows_exec.wrap_default_shell_argv(original, module)


def _provider_overrides(original: Any, module: Any) -> Any:
    from omnigent.inner import windows_codex_auth

    return windows_codex_auth.wrap_provider_codex_config_overrides(original)


def _pi_auth_command(original: Any, module: Any) -> Any:
    from omnigent.harnesses.pi_native import windows_auth_command

    return windows_auth_command.wrap_auth_command(original)


def _codex_bridge_state_lock(original: Any, module: Any) -> Any:
    from omnigent.harnesses.codex_native import windows_bridge_lock

    return windows_bridge_lock.wrap_bridge_state_lock(original, module._STATE_LOCK_FILE)


register(
    Patch(
        "omnigent.harnesses.codex_native.bridge",
        "_bridge_state_lock",
        _codex_bridge_state_lock,
        "58fcd5a91fe87a32",
        "serialise native Codex bridge-state writes across processes with a file lock",
    )
)

for _module, _attr, _factory, _fingerprint, _why in (
    (
        _PLATFORM,
        "normalize_interactive_shells",
        _normalize_shells,
        "dd7df3535f6ae1fd",
        "accept native Windows shells",
    ),
    *(
        (
            module_name,
            "normalize_interactive_shells",
            _host_reported_shells,
            # The imported name is already the _platform wrapper above, pinned here.
            "f9e57e0080416a3c",
            "keep a host's reported shells whatever platform the server runs on",
        )
        for module_name in (
            "omnigent.server.host_registry",
            "omnigent.server.routes._sessions.common",
        )
    ),
    (
        _PLATFORM,
        "_resolve_interactive_shell",
        _resolve_shell,
        "ea771b11023267ff",
        "resolve pwsh, powershell, cmd, Git Bash",
    ),
    (
        _PLATFORM,
        "default_interactive_shell",
        _default_shell,
        "3ae6d5e4bc6da4e8",
        "default to a native Windows shell",
    ),
    (
        _PLATFORM,
        "installed_interactive_shells",
        _installed_shells,
        "f1ee2bb43e6b2f9f",
        "offer native Windows shells, not WSL bash",
    ),
    (
        _PLATFORM,
        "WINDOWS_ENV_PASSTHROUGH",
        _windows_env_passthrough,
        None,
        "keep the temp and program folders and the user name in a session's environment",
    ),
    (
        _PLATFORM,
        "default_shell_argv",
        _default_shell_argv,
        "86f9adf1110c66ab",
        "keep cmd from running a workspace program in place of an auth command",
    ),
    (
        _CODEX_EXECUTOR,
        "_provider_codex_config_overrides",
        _provider_overrides,
        "cfdc6973968340d5",
        "run the provider auth command without sh -c",
    ),
    (
        _PI_AUTH,
        "wrap_auth_command",
        _pi_auth_command,
        "92f7d363d07501e2",
        "quote the Pi auth helper line for cmd",
    ),
    (
        "omnigent.host.git_worktree",
        "remove_worktree",
        _remove_worktree,
        "a3db0f7b45da7f8f",
        "let exiting runners leave a worktree before Windows removes it",
    ),
    (
        "omnigent.host.git_worktree",
        "_create_worktree",
        _create_worktree,
        "9b2a497c2b49e000",
        "delete the branch a failed worktree create left behind",
    ),
    (
        "omnigent.host.connect",
        "HostProcess._handle_remove_worktree",
        _handle_remove_worktree,
        "2e6513300e68d6ec",
        "mark runners stopped by worktree cleanup as intentional exits",
    ),
    (
        _WORKSPACE_RUNNER,
        "_start_child",
        _owned_popen,
        "feefd48a88197047",
        "start each search and Git child with overlapped pipes in a kill-on-close job",
    ),
    (
        _WORKSPACE_RUNNER,
        "_kill_group",
        _kill_group,
        "31691da1c4e54312",
        "kill a search or Git child's job instead of its POSIX process group",
    ),
    (
        _WORKSPACE_RUNNER,
        "_EXIT_WATCHERS",
        _exit_watchers,
        None,
        "watch a search or Git child's exit through a process handle",
    ),
    (
        _WORKSPACE_RUNNER,
        "runs_on_this_host",
        _runs_on_this_host,
        "9b6441c1ac7c3490",
        "let listings ask Git what it ignores without POSIX process groups",
    ),
):
    register(Patch(_module, _attr, _factory, _fingerprint, _why))
