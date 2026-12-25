"""Make Codex's encrypted MCP logins readable from Omnigent's private Codex homes on Windows.

On Windows Codex keeps MCP OAuth tokens in ``CODEX_HOME/secrets/mcp_oauth.age``, encrypted
with a key stored in Credential Manager under a name derived from the home's path. A private
home therefore finds neither, and a ``required`` MCP server stops Codex from starting a thread.
Other platforms store the token under a path-independent keyring name, so they are unaffected.

Each private home gets a link to the real ``secrets`` folder and the same key under its own
name. The names created are recorded, and removed once their private home is gone.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import re
from pathlib import Path
from typing import Any, Protocol

from filelock import FileLock

from omnigent.inner import windows_links

_logger = logging.getLogger(__name__)

_SECRETS_DIR = "secrets"
_MCP_LOGIN_STORE = "mcp_oauth.age"
# Codex's keyring service; the Rust keyring crate names Windows entries "<account>.<service>".
_KEYRING_SERVICE = "codex"
_CRED_TYPE_GENERIC = 1
# Windows takes about 0.25 s per delete, and a Codex start waits for this.
_MAX_DELETES_PER_PRUNE = 8
_ERROR_NOT_FOUND = 1168


class CredentialStore(Protocol):
    """The subset of ``win32ctypes.pywin32.win32cred`` this module uses."""

    def CredRead(self, TargetName: str, Type: int) -> dict[str, Any]: ...
    def CredWrite(self, Credential: dict[str, Any], Flags: int) -> None: ...
    def CredDelete(self, TargetName: str, Type: int) -> None: ...


def keyring_account(codex_home: Path) -> str:
    """Return Codex's Credential Manager account for *codex_home*'s secrets key.

    Mirrors Codex's ``compute_keyring_account``: SHA-256 of the canonical path, which Rust
    spells with the ``\\\\?\\`` prefix on Windows, shortened to 16 hex digits.
    """
    canonical = "\\\\?\\" + os.path.realpath(codex_home)
    return "secrets|" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


_ACCOUNT_SHAPE = re.compile(r"secrets\|[0-9a-f]{16}")


def _target(account: str) -> str:
    return f"{account}.{_KEYRING_SERVICE}"


def _windows_credentials() -> CredentialStore:
    # pywin32-ctypes is installed (via keyring) on Windows only, so import it by name.
    import importlib

    win32cred: Any = importlib.import_module("win32ctypes.pywin32.win32cred")
    return win32cred


def _record_path() -> Path:
    return Path.home() / ".omnigent" / "codex-mcp-login-shares.json"


def _read_record(path: Path) -> dict[str, str]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {str(key): str(home) for key, home in value.items()} if isinstance(value, dict) else {}


def _write_record(path: Path, shares: dict[str, str]) -> None:
    """Replace the record atomically so a crash never leaves a truncated file."""
    temp = path.with_name(path.name + ".tmp")
    try:
        temp.write_text(json.dumps(shares, indent=2, sort_keys=True), encoding="utf-8")
        os.replace(temp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            temp.unlink()
        raise


def _not_found(exc: Exception) -> bool:
    return getattr(exc, "winerror", None) == _ERROR_NOT_FOUND


def _link_secrets_dir(target_dir: Path, source_secrets: Path) -> bool:
    """Point the private ``secrets`` folder at the real one; an empty leftover is replaced."""
    private = target_dir / _SECRETS_DIR
    if windows_links.is_link(private):
        if windows_links.links_to(private, source_secrets):
            return True
        windows_links.remove_link(private)
    elif private.is_dir():
        if any(private.iterdir()):
            return False  # a store Codex filled here itself; leave it alone
        private.rmdir()
    return windows_links.link_entry(private, source_secrets)


def share_mcp_login_store(
    target_dir: Path,
    source_dir: Path,
    *,
    credentials: CredentialStore | None = None,
    record_path: Path | None = None,
) -> None:
    """Let a private Codex home read and refresh the real home's encrypted MCP logins.

    Best effort: any failure leaves the private home as upstream builds it.
    """
    source_secrets = source_dir / _SECRETS_DIR
    if not (source_secrets / _MCP_LOGIN_STORE).is_file():
        return
    store = credentials if credentials is not None else _windows_credentials()
    record = record_path if record_path is not None else _record_path()
    try:
        record.parent.mkdir(parents=True, exist_ok=True)
        with FileLock(str(record) + ".lock", timeout=10):
            shares = _read_record(record)
            _prune(shares, store, keep=keyring_account(source_dir))
            if not _link_secrets_dir(target_dir, source_secrets):
                return
            account = keyring_account(target_dir)
            if account == keyring_account(source_dir):
                return
            key = store.CredRead(_target(keyring_account(source_dir)), _CRED_TYPE_GENERIC)
            # Record first: a recorded but unwritten key is harmless, an unrecorded one leaks.
            shares[account] = str(target_dir)
            _write_record(record, shares)
            store.CredWrite(
                {
                    "Type": _CRED_TYPE_GENERIC,
                    "TargetName": _target(account),
                    "UserName": account,
                    # CredRead returns raw bytes but CredWrite stores text as UTF-16, which
                    # is how Codex saved the key; decode so the stored bytes stay identical.
                    "CredentialBlob": bytes(key["CredentialBlob"]).decode(
                        "utf-16-le", errors="surrogatepass"
                    ),
                    "Persist": key.get("Persist", 2),
                },
                0,
            )
    except Exception as exc:  # noqa: BLE001 - never block a launch; upstream behaviour remains
        if not _not_found(exc):
            _logger.warning("Could not share Codex MCP logins with %s: %r", target_dir, exc)


def _prune(shares: dict[str, str], store: CredentialStore, *, keep: str | None = None) -> None:
    """Delete keys created for private homes that are gone or lost their login store.

    A home whose removal stopped halfway keeps its folder but no longer its ``secrets`` link.

    Entries that are not a Codex-shaped account, or are the real home's own, are dropped
    from the record without touching Credential Manager. The rest waits for the next call.
    """
    deletes = 0
    for account, home in list(shares.items()):
        if not _ACCOUNT_SHAPE.fullmatch(account) or account == keep:
            del shares[account]
            continue
        if os.path.lexists(Path(home) / _SECRETS_DIR):
            continue
        if deletes == _MAX_DELETES_PER_PRUNE:
            return
        deletes += 1
        try:
            store.CredDelete(_target(account), _CRED_TYPE_GENERIC)
        except Exception as exc:  # noqa: BLE001
            if not _not_found(exc):
                continue  # retry on a later launch
        del shares[account]


def prune_shared_mcp_logins(
    *,
    credentials: CredentialStore | None = None,
    record_path: Path | None = None,
    source_dir: Path | None = None,
) -> None:
    """Remove keys left for deleted private homes; safe to call at any time."""
    record = record_path if record_path is not None else _record_path()
    if not record.is_file():
        return
    store = credentials if credentials is not None else _windows_credentials()
    with contextlib.suppress(Exception), FileLock(str(record) + ".lock", timeout=10):
        shares = _read_record(record)
        keep = keyring_account(source_dir) if source_dir is not None else None
        _prune(shares, store, keep=keep)
        _write_record(record, shares)
