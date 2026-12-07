"""Locale-proof text, file locks and owner-only secret files for the Windows CLI."""

# ruff: noqa: ARG001

from __future__ import annotations

from typing import Any

from omnigent._fork.patches import Patch, register


def _exec_git(original: Any, module: Any) -> Any:
    from omnigent import windows_text_encoding
    from omnigent.host import windows_worktree_create

    def exec_git(args: list[str], *, cwd: str, timeout: float) -> Any:
        return windows_text_encoding.git_text_run(
            windows_worktree_create.checkout_args(args), cwd, timeout
        )

    return exec_git


def _token_file_lock(original: Any, module: Any) -> Any:
    from omnigent import windows_file_locks

    return windows_file_locks.wrap_token_file_lock(module, original)


def _set_disabled(original: Any, module: Any) -> Any:
    from omnigent import windows_file_locks

    return windows_file_locks.wrap_set_disabled(module, original)


def _write_secrets_file(original: Any, module: Any) -> Any:
    from omnigent import windows_secret_files

    return windows_secret_files.wrap_write_secrets_file(module, original)


def _cookie_secret(original: Any, module: Any) -> Any:
    from omnigent import windows_secret_files

    return windows_secret_files.wrap_cookie_secret(module, original)


register(
    Patch(
        "omnigent.host.git_worktree",
        "_exec_git",
        _exec_git,
        "57c65922ddf8e79e",
        "decode git output as UTF-8 so non-ASCII paths survive a cp1252 locale, and "
        "create worktrees with core.longpaths and without git's progress output",
    )
)
register(
    Patch(
        "omnigent.cli_auth",
        "_token_file_lock",
        _token_file_lock,
        None,  # decorated upstream; pinned in tests/cli/test_windows_encoding_cli.py
        "serialise token refreshes across processes with a file lock on Windows",
    )
)
register(
    Patch(
        "omnigent.mcp_disabled_servers",
        "set_disabled",
        _set_disabled,
        "86ca4195fe841fdd",
        "write the disabled-server list on Windows with a file lock instead of failing",
    )
)
register(
    Patch(
        "omnigent.onboarding.secrets",
        "_write_secrets_file",
        _write_secrets_file,
        "affdbf6d45f2a47f",
        "store the secrets file with an owner-only DACL; chmod changes no Windows ACL",
    )
)
register(
    Patch(
        "omnigent.server.accounts_secret",
        "load_or_generate_cookie_secret",
        _cookie_secret,
        "a39b3c94b1bf496a",
        "store the cookie secret with an owner-only DACL; chmod changes no Windows ACL",
    )
)
