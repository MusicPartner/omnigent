"""Owner-only Windows storage for the CLI login token file.

``chmod`` changes no Windows ACL, so tokens under a data directory that grants other users
access would be readable by them. The temp file gets a protected owner-only DACL at creation
and keeps it through the atomic rename.
"""

from __future__ import annotations

import contextlib
import functools
import json
import os
import secrets
from collections.abc import Callable
from pathlib import Path
from typing import Any

from omnigent._platform import IS_WINDOWS
from omnigent.windows_file_locks import replace_with_retry


def owner_only_acl() -> Any:
    from omnigent.inner.claude_sdk_key_file import _WindowsOwnerAcl

    return _WindowsOwnerAcl()


def write_private_bytes_file(
    path: Path, payload: bytes, owner_acl: Any = None, *, what: str = "private data"
) -> None:
    """Atomically replace ``path`` with an owner-only file; fail closed without ACL support."""
    acl = owner_acl if owner_acl is not None else owner_only_acl()
    parent = path.parent
    if not parent.is_dir():
        parent.parent.mkdir(parents=True, exist_ok=True)
        try:
            acl.create_directory(parent)
        except OSError:
            if not parent.is_dir():
                raise
    tmp_path = parent / f".{path.name}.{secrets.token_hex(8)}.tmp"
    replaced = False
    try:
        try:
            acl.write_file(tmp_path, payload)
        except OSError as exc:
            raise OSError(f"Could not store {what} with owner-only access: {path}") from exc
        with open(tmp_path, "rb+") as stream:
            os.fsync(stream.fileno())
        replace_with_retry(str(tmp_path), path)
        replaced = True
    finally:
        if not replaced:
            with contextlib.suppress(FileNotFoundError):
                tmp_path.unlink()


def write_private_tokens_file(path: Path, data: dict[str, Any], owner_acl: Any = None) -> None:
    """Atomically replace ``path`` with the owner-only JSON login token file."""
    payload = json.dumps(data, indent=2).encode("utf-8")
    write_private_bytes_file(path, payload, owner_acl, what="login tokens")


def wrap_write_tokens_file(original: Callable[..., None]) -> Callable[..., None]:
    """Use the owner-only writer on Windows; other platforms keep the POSIX modes."""

    @functools.wraps(original)
    def write_tokens_file(path: Path, data: dict[str, Any]) -> None:
        if not IS_WINDOWS:
            original(path, data)
            return
        write_private_tokens_file(path, data)

    return write_tokens_file
