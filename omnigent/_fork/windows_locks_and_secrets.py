"""File locks, owner-only secret files and credential variable spellings on Windows.

The spelling rules for child environments live in :mod:`omnigent.inner.secret_env`.
"""

# ruff: noqa: ARG001

from __future__ import annotations

import contextlib
import functools
from typing import Any

from omnigent._fork.patches import Patch, register


def _token_file_lock(original: Any, module: Any) -> Any:
    from omnigent import windows_file_locks

    return windows_file_locks.wrap_token_file_lock(module, original)


def _write_secrets_file(original: Any, module: Any) -> Any:
    from omnigent import windows_secret_files

    return windows_secret_files.wrap_write_secrets_file(module, original)


def _cookie_secret(original: Any, module: Any) -> Any:
    from omnigent import windows_secret_files

    return windows_secret_files.wrap_cookie_secret(module, original)


def _terminal_pane_environment(original: Any, module: Any) -> Any:
    from omnigent.inner import secret_env

    return secret_env.wrap_terminal_pane_environment(original)


def _stdio_client(original: Any, module: Any) -> Any:
    from omnigent.inner import secret_env

    return secret_env.wrap_stdio_client(original)


def _record_key_owner(original: Any, module: Any) -> Any:
    @functools.wraps(original)
    def wrapper(self: Any, secret: str) -> None:
        original(self, secret)
        if module.os.name == "nt":
            from omnigent.native.owner_claim import write_owner_claim

            # Without the record the key works and the sweep leaves it.
            with contextlib.suppress(OSError):
                write_owner_claim(self.directory)

    return wrapper


def _remove_key_owner(original: Any, module: Any) -> Any:
    @functools.wraps(original)
    def wrapper(self: Any) -> None:
        if module.os.name == "nt":
            from omnigent.native.owner_claim import OWNER_PID_FILENAME

            # *original* reports a folder that it cannot remove.
            with contextlib.suppress(OSError):
                (self.directory / OWNER_PID_FILENAME).unlink()
        original(self)

    return wrapper


for _method, _factory, _fingerprint, _reason in (
    (
        "__init__",
        _record_key_owner,
        "3ee967f01a135027",
        "record whose key it is, for the sweep on Windows",
    ),
    (
        "close",
        _remove_key_owner,
        "5b40f6106665e959",
        "remove the record of the key's owner on Windows",
    ),
):
    register(
        Patch(
            "omnigent.inner.claude_sdk_key_file",
            f"PrivateStaticKeyFile.{_method}",
            _factory,
            _fingerprint,
            _reason,
        )
    )
register(
    Patch(
        "omnigent.cli_auth",
        "_token_file_lock",
        _token_file_lock,
        "82d465548be406e3",
        "serialise token refreshes across processes with a file lock on Windows",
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
register(
    Patch(
        "omnigent.inner.terminal",
        "terminal_pane_environment",
        _terminal_pane_environment,
        "ad281d62296d6905",
        "on Windows, unset and override every spelling of a pane's credential names",
    )
)
register(
    Patch(
        "omnigent.tools.mcp",
        "stdio_client",
        _stdio_client,
        "f7a05f63ab657fb3",
        "on Windows, start a stdio MCP server with the spec's spelling of each env name",
    )
)
