"""The local credential key file on Windows: owner-only ACL and a racing creator."""

from __future__ import annotations

import os
import threading
from pathlib import Path

import pytest

from omnigent.stores.credential_store import local_cipher, windows_local_key
from omnigent.stores.credential_store.local_cipher import LocalKeyError, generate_local_key

pytestmark = pytest.mark.skipif(os.name != "nt", reason="Windows ACLs")


def test_new_key_file_gets_an_owner_only_acl(tmp_path: Path) -> None:
    """The patched upstream reader creates the file with a verified owner-only DACL."""
    from omnigent.inner.claude_sdk_key_file import _WindowsOwnerAcl

    path = tmp_path / "keys" / "credential.key"
    key = local_cipher._read_key_file(path)

    _WindowsOwnerAcl().verify(path, directory=False)
    assert local_cipher._read_key_file(path) == key


def test_losing_creator_reads_the_winners_key(tmp_path: Path) -> None:
    """A process that loses the exclusive create waits for and returns the winner's key."""
    path = tmp_path / "credential.key"
    path.touch()  # the winner created the file but has not written the key yet
    winner_key = generate_local_key()

    def write_later() -> None:
        path.write_text(winner_key + "\n", encoding="ascii")

    timer = threading.Timer(0.2, write_later)
    timer.start()
    try:
        key = windows_local_key.read_key_file(path, local_cipher)
    finally:
        timer.join()

    assert key == local_cipher._decode_key(winner_key, "test")


def test_empty_key_file_is_refused_after_the_wait(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A file that stays empty is an invalid key, not a hang."""
    monkeypatch.setattr(windows_local_key, "_WINNER_WAIT_SECONDS", 0.1)
    path = tmp_path / "credential.key"
    path.touch()

    with pytest.raises(LocalKeyError):
        windows_local_key.read_key_file(path, local_cipher)


def test_failed_protection_leaves_no_empty_key_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A key file that cannot be protected is removed, so the next start creates it again."""

    def refuse(path: Path, *, directory: bool) -> None:
        raise OSError("ACL refused")

    monkeypatch.setattr(windows_local_key, "protect_private_path", refuse)
    path = tmp_path / "credential.key"

    with pytest.raises(OSError, match="ACL refused"):
        windows_local_key.read_key_file(path, local_cipher)
    assert not path.exists()
