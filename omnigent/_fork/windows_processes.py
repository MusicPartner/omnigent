"""Windows process and shell fixes: native shells, auth commands, locks, quoting."""

# ruff: noqa: ARG001

from __future__ import annotations

from typing import Any

from omnigent._fork.patches import Patch, register

_PLATFORM = "omnigent._platform"
_DATABRICKS = "omnigent.inner.databricks_executor"
_CODEX_EXECUTOR = "omnigent.inner.codex_executor"
_PI_AUTH = "omnigent.harnesses.pi_native.auth_command"


def _normalize_shells(original: Any, module: Any) -> Any:
    from omnigent.terminals import windows_shells

    return windows_shells.wrap_normalize_interactive_shells(original)


def _resolve_shell(original: Any, module: Any) -> Any:
    from omnigent.terminals import windows_shells

    return windows_shells.wrap_resolve_interactive_shell(original)


def _default_shell(original: Any, module: Any) -> Any:
    from omnigent.terminals import windows_shells

    return windows_shells.wrap_default_interactive_shell(original)


def _installed_shells(original: Any, module: Any) -> Any:
    from omnigent.terminals import windows_shells

    return windows_shells.wrap_installed_interactive_shells(original)


def _databricks_token_command(original: Any, module: Any) -> Any:
    from omnigent.inner import windows_codex_auth

    return windows_codex_auth.wrap_databricks_bearer_token_command(original)


def _databricks_overrides(original: Any, module: Any) -> Any:
    from omnigent.inner import windows_codex_auth

    return windows_codex_auth.wrap_databricks_codex_config_overrides(original)


def _provider_overrides(original: Any, module: Any) -> Any:
    from omnigent.inner import windows_codex_auth

    return windows_codex_auth.wrap_provider_codex_config_overrides(original)


def _pi_auth_command(original: Any, module: Any) -> Any:
    from omnigent.harnesses.pi_native import windows_auth_command

    return windows_auth_command.wrap_auth_command(original)


for _module, _attr, _factory, _fingerprint, _why in (
    (
        _PLATFORM,
        "normalize_interactive_shells",
        _normalize_shells,
        "dd7df3535f6ae1fd",
        "accept native Windows shells",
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
        _DATABRICKS,
        "databricks_bearer_token_command",
        _databricks_token_command,
        "c7b42813825e4a66",
        "mint the bearer with Python, not sh and jq",
    ),
    (
        _CODEX_EXECUTOR,
        "_databricks_codex_config_overrides",
        _databricks_overrides,
        "be12a9fc3e19c202",
        "run the auth command without sh -c",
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
):
    register(Patch(_module, _attr, _factory, _fingerprint, _why))
