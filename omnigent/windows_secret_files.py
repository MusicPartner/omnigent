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
from omnigent.windows_auth_tokens import owner_only_acl, write_private_bytes_file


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


def _restrict_cookie_secret(path: Path, secret: str) -> None:
    """Rewrite the same secret owner-only, or raise an error that names the way out."""
    try:
        write_private_bytes_file(path, secret.encode("utf-8") + b"\n", what="the cookie secret")
    except OSError as exc:
        raise OSError(
            f"Could not store the cookie secret with owner-only access: {path}. Other accounts "
            "may be able to read it. Make the file writable, close programs that hold it open, "
            "or set OMNIGENT_ACCOUNTS_COOKIE_SECRET instead."
        ) from exc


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
                    owner_only_acl().verify(path, directory=False)
                except OSError:
                    _restrict_cookie_secret(path, existing)
                    module.logger.warning(
                        "accounts: other accounts may have been able to read the cookie secret "
                        "in %s; it is now owner-only. If that folder was shared, replace the "
                        "secret: delete the file and restart (everyone signs in again).",
                        path,
                    )
                return existing
        fresh = secrets.token_hex(32)
        write_private_bytes_file(path, fresh.encode("ascii") + b"\n", what="the cookie secret")
        module.logger.info("accounts: minted new cookie secret at %s", path)
        return fresh

    return load_or_generate_cookie_secret
