"""Owner-only Windows storage for secret files that upstream protects with ``chmod 0600``.

``chmod`` changes no Windows ACL, so these files would inherit the data directory's access.
Writes go through the owner-only DACL helper and fail closed when it cannot be applied.
"""

from __future__ import annotations

import functools
import json
import os
import secrets
from collections.abc import Callable
from pathlib import Path
from typing import Any

from omnigent._platform import IS_WINDOWS
from omnigent.windows_auth_tokens import _owner_acl, write_private_bytes_file


def wrap_write_secrets_file(
    module: Any, original: Callable[[dict[str, str]], None]
) -> Callable[[dict[str, str]], None]:
    """Store the file-backend secrets mapping with an owner-only DACL on Windows."""

    @functools.wraps(original)
    def write_secrets_file(secret_values: dict[str, str]) -> None:
        if not IS_WINDOWS:
            original(secret_values)
            return
        payload = json.dumps(secret_values, indent=2).encode("utf-8")
        write_private_bytes_file(Path(module._secrets_path()), payload, what="secrets")

    return write_secrets_file


def wrap_cookie_secret(module: Any, original: Callable[..., str]) -> Callable[..., str]:
    """Keep the cookie secret in an owner-only file on Windows, including one already there."""

    @functools.wraps(original)
    def load_or_generate_cookie_secret(data_dir: str | os.PathLike[str]) -> str:
        if not IS_WINDOWS:
            return original(data_dir)
        env_value = os.environ.get("OMNIGENT_ACCOUNTS_COOKIE_SECRET")
        if env_value:
            return env_value
        path = Path(data_dir) / module._SECRET_FILENAME
        if path.exists():
            existing = path.read_text(encoding="utf-8").strip()
            if existing:
                try:
                    _owner_acl().verify(path, directory=False)
                except OSError:
                    payload = existing.encode("utf-8") + b"\n"
                    write_private_bytes_file(path, payload, what="the cookie secret")
                return existing
        fresh = secrets.token_hex(32)
        write_private_bytes_file(path, fresh.encode("ascii") + b"\n", what="the cookie secret")
        module.logger.info("accounts: minted new cookie secret at %s", path)
        return fresh

    return load_or_generate_cookie_secret
