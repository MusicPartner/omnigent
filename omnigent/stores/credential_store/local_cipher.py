"""AES-GCM :class:`SecretCipher` with a locally held key, for self-hosted servers.

A deployment without KMS or Vault can still store connection keys: set
``OMNIGENT_CREDENTIAL_LOCAL_KEY`` (a base64 32-byte key) or
``OMNIGENT_CREDENTIAL_LOCAL_KEY_FILE`` (a file holding one; created owner-only
when missing). The key never enters the database, so a database dump alone
does not reveal the secrets.

Each secret is bound to its row identity as AES-GCM associated data, so a
ciphertext copied to another row fails authentication. Like the other
backends, a wrong context or a tampered blob reads as ``None`` (reconnect). A
ciphertext written under a different key is a store-wide failure, not a
per-row one, and raises :class:`LocalKeyMismatchError` so a repointed or
rotated key is noticed instead of masquerading as every user being
disconnected. There is no in-place rotation: re-enter the secrets after
changing the key.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import logging
import os
import stat
import sys
from pathlib import Path

from omnigent.stores.credential_store.secret_cipher import SecretContext

_logger = logging.getLogger(__name__)

CREDENTIAL_LOCAL_KEY_ENV_VAR = "OMNIGENT_CREDENTIAL_LOCAL_KEY"
CREDENTIAL_LOCAL_KEY_FILE_ENV_VAR = "OMNIGENT_CREDENTIAL_LOCAL_KEY_FILE"

_ENVELOPE_PREFIX = "oslocal"
_KEY_BYTES = 32
_NONCE_BYTES = 12


class LocalKeyError(ValueError):
    """The configured local key is missing, malformed or readable by others."""


class LocalKeyMismatchError(RuntimeError):
    """Stored ciphertext was written under a different local key."""


def generate_local_key() -> str:
    """A fresh random key in the form the env var and key file accept."""
    return base64.b64encode(os.urandom(_KEY_BYTES)).decode("ascii")


def _decode_key(text: str, source: str) -> bytes:
    try:
        key = base64.b64decode(text.strip(), validate=True)
    except (binascii.Error, ValueError) as exc:
        raise LocalKeyError(f"{source} is not valid base64") from exc
    if len(key) != _KEY_BYTES:
        raise LocalKeyError(
            f"{source} must decode to {_KEY_BYTES} bytes (use generate_local_key())"
        )
    return key


def _read_key_file(path: Path) -> bytes:
    """Read the key file, creating it owner-only when absent."""
    if os.name == "nt":
        # Windows: owner-only ACL and a racing creator (leaf module, imported lazily).
        from omnigent.stores.credential_store import windows_local_key

        return windows_local_key.read_key_file(path, sys.modules[__name__])
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="ascii") as handle:
            handle.write(generate_local_key() + "\n")
        _logger.info("credential_store: created the local key file")
    # Windows reports synthetic mode bits, so the check applies to POSIX only.
    if os.name != "nt" and stat.S_IMODE(path.stat().st_mode) & 0o077:
        raise LocalKeyError(
            f"The credential key file {path} is accessible to other users; run chmod 600 on it"
        )
    return _decode_key(path.read_text(encoding="ascii"), "The credential key file")


class LocalSecretCipher:
    """:class:`SecretCipher` using AES-256-GCM under one local key.

    :param key: The 32-byte key.
    """

    def __init__(self, key: bytes) -> None:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        if len(key) != _KEY_BYTES:
            raise LocalKeyError(f"The local key must be {_KEY_BYTES} bytes")
        self._aead = AESGCM(key)
        # Names the key inside each ciphertext so a key change is detectable.
        self._key_id = hashlib.sha256(b"omnigent-local-key-id" + key).hexdigest()[:12]

    @staticmethod
    def _aad(context: SecretContext) -> bytes:
        return json.dumps(dict(context), sort_keys=True, separators=(",", ":")).encode("utf-8")

    def encrypt(self, plaintext: str, *, context: SecretContext) -> str:
        nonce = os.urandom(_NONCE_BYTES)
        sealed = self._aead.encrypt(nonce, plaintext.encode("utf-8"), self._aad(context))
        blob = base64.urlsafe_b64encode(nonce + sealed).decode("ascii")
        return f"{_ENVELOPE_PREFIX}:{self._key_id}:{blob}"

    def decrypt(self, ciphertext: str, *, context: SecretContext) -> str | None:
        """The plaintext, or ``None`` for a wrong context or a corrupt blob.

        :raises LocalKeyMismatchError: When the blob was written under another key.
        """
        from cryptography.exceptions import InvalidTag

        prefix, _, rest = ciphertext.partition(":")
        key_id, _, blob = rest.partition(":")
        if prefix != _ENVELOPE_PREFIX or not key_id or not blob:
            _logger.warning("credential_store: stored ciphertext is not a local-cipher envelope")
            return None
        if key_id != self._key_id:
            raise LocalKeyMismatchError(
                "The stored credentials were encrypted under a different local key "
                f"(stored key {key_id}, configured key {self._key_id}). Restore the "
                "original key; changing it requires re-entering every stored secret."
            )
        try:
            raw = base64.urlsafe_b64decode(blob.encode("ascii"))
            if len(raw) <= _NONCE_BYTES:
                raise ValueError("truncated")
            plain = self._aead.decrypt(raw[:_NONCE_BYTES], raw[_NONCE_BYTES:], self._aad(context))
        except (ValueError, binascii.Error, InvalidTag):
            _logger.warning(
                "credential_store: local cipher could not decrypt (wrong context or "
                "corrupt) — the affected credential will read as disconnected"
            )
            return None
        return plain.decode("utf-8")


def build_local_secret_cipher() -> LocalSecretCipher | None:
    """The local cipher from the environment, or ``None`` when no key is configured.

    :raises LocalKeyError: When both sources are set, or the key is malformed or
        its file is readable by other users.
    """
    inline = os.environ.get(CREDENTIAL_LOCAL_KEY_ENV_VAR, "").strip()
    file_path = os.environ.get(CREDENTIAL_LOCAL_KEY_FILE_ENV_VAR, "").strip()
    if inline and file_path:
        raise LocalKeyError(
            f"Set only one of {CREDENTIAL_LOCAL_KEY_ENV_VAR} and "
            f"{CREDENTIAL_LOCAL_KEY_FILE_ENV_VAR}"
        )
    if inline:
        return LocalSecretCipher(_decode_key(inline, CREDENTIAL_LOCAL_KEY_ENV_VAR))
    if file_path:
        return LocalSecretCipher(_read_key_file(Path(file_path)))
    return None
