"""The local AES-GCM credential cipher: round trip, binding, tampering, key changes."""

from __future__ import annotations

import os

import pytest

from omnigent.stores.credential_store.local_cipher import (
    CREDENTIAL_LOCAL_KEY_ENV_VAR,
    CREDENTIAL_LOCAL_KEY_FILE_ENV_VAR,
    LocalKeyError,
    LocalKeyMismatchError,
    LocalSecretCipher,
    build_local_secret_cipher,
    generate_local_key,
)
from omnigent.stores.credential_store.secret_cipher import (
    CREDENTIAL_CIPHER_ENV_VAR,
    SecretCipher,
    build_secret_cipher,
)

CTX_A = {"workspace_id": "0", "user_id": "alice", "provider": "connections", "account_id": "a"}
CTX_B = {**CTX_A, "account_id": "b"}


def _cipher(seed: int = 1) -> LocalSecretCipher:
    return LocalSecretCipher(bytes([seed]) * 32)


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        CREDENTIAL_LOCAL_KEY_ENV_VAR,
        CREDENTIAL_LOCAL_KEY_FILE_ENV_VAR,
        CREDENTIAL_CIPHER_ENV_VAR,
        "OMNIGENT_CREDENTIAL_KMS_KEY_ID",
        "OMNIGENT_CREDENTIAL_VAULT_KEY",
    ):
        monkeypatch.delenv(name, raising=False)


def test_round_trip_and_port() -> None:
    cipher = _cipher()
    assert isinstance(cipher, SecretCipher)
    sealed = cipher.encrypt("sk-secret", context=CTX_A)
    assert "sk-secret" not in sealed
    assert cipher.decrypt(sealed, context=CTX_A) == "sk-secret"
    # A fresh nonce every time.
    assert sealed != cipher.encrypt("sk-secret", context=CTX_A)


def test_other_row_identity_reads_as_none() -> None:
    cipher = _cipher()
    assert cipher.decrypt(cipher.encrypt("x", context=CTX_A), context=CTX_B) is None


def test_tampered_or_garbage_blob_reads_as_none() -> None:
    cipher = _cipher()
    sealed = cipher.encrypt("x", context=CTX_A)
    head, _, blob = sealed.rpartition(":")
    flipped = blob[:-4] + ("AAAA" if not blob.endswith("AAAA") else "BBBB")
    assert cipher.decrypt(f"{head}:{flipped}", context=CTX_A) is None
    assert cipher.decrypt(f"{head}:AAAA", context=CTX_A) is None
    assert cipher.decrypt("not-an-envelope", context=CTX_A) is None


def test_a_different_key_refuses_with_the_rotation_message() -> None:
    sealed = _cipher(1).encrypt("x", context=CTX_A)
    with pytest.raises(LocalKeyMismatchError, match="re-entering every stored secret"):
        _cipher(2).decrypt(sealed, context=CTX_A)


def test_key_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(CREDENTIAL_LOCAL_KEY_ENV_VAR, generate_local_key())
    cipher = build_local_secret_cipher()
    assert cipher is not None
    assert cipher.decrypt(cipher.encrypt("x", context=CTX_A), context=CTX_A) == "x"


@pytest.mark.parametrize("bad", ["not base64!!", "QUJD"])
def test_malformed_key_is_rejected(monkeypatch: pytest.MonkeyPatch, bad: str) -> None:
    monkeypatch.setenv(CREDENTIAL_LOCAL_KEY_ENV_VAR, bad)
    with pytest.raises(LocalKeyError):
        build_local_secret_cipher()


def test_unset_is_none_and_both_sources_conflict(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    assert build_local_secret_cipher() is None
    monkeypatch.setenv(CREDENTIAL_LOCAL_KEY_ENV_VAR, generate_local_key())
    monkeypatch.setenv(CREDENTIAL_LOCAL_KEY_FILE_ENV_VAR, str(tmp_path / "k"))
    with pytest.raises(LocalKeyError, match="only one"):
        build_local_secret_cipher()


def test_key_file_is_created_once_and_reused(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    path = tmp_path / "keys" / "credential.key"
    monkeypatch.setenv(CREDENTIAL_LOCAL_KEY_FILE_ENV_VAR, str(path))
    first = build_local_secret_cipher()
    assert first is not None and path.exists()
    sealed = first.encrypt("x", context=CTX_A)
    second = build_local_secret_cipher()
    assert second is not None
    assert second.decrypt(sealed, context=CTX_A) == "x"


@pytest.mark.skipif(os.name == "nt", reason="POSIX mode bits")
def test_key_file_readable_by_others_is_refused(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    path = tmp_path / "credential.key"
    path.write_text(generate_local_key() + "\n", encoding="ascii")
    path.chmod(0o644)
    monkeypatch.setenv(CREDENTIAL_LOCAL_KEY_FILE_ENV_VAR, str(path))
    with pytest.raises(LocalKeyError, match="chmod 600"):
        build_local_secret_cipher()


def test_selected_through_the_shared_builder(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(CREDENTIAL_LOCAL_KEY_ENV_VAR, generate_local_key())
    assert isinstance(build_secret_cipher(), LocalSecretCipher)
    monkeypatch.setenv(CREDENTIAL_CIPHER_ENV_VAR, "local")
    assert isinstance(build_secret_cipher(), LocalSecretCipher)
    monkeypatch.setenv("OMNIGENT_CREDENTIAL_KMS_KEY_ID", "alias/x")
    monkeypatch.delenv(CREDENTIAL_CIPHER_ENV_VAR)
    with pytest.raises(ValueError, match="multiple credential backends"):
        build_secret_cipher()


def test_explicit_local_without_key_is_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(CREDENTIAL_CIPHER_ENV_VAR, "local")
    with pytest.raises(ValueError, match="key is unset"):
        build_secret_cipher()
