from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from omnigent.inner import codex_windows_mcp_login as mcp_login
from omnigent.inner import windows_links


class FakeCredentials:
    """Credential Manager stand-in keyed by target name, converting blobs like ``win32cred``.

    ``CredRead`` returns the stored bytes; ``CredWrite`` stores text as UTF-16 and first
    decodes a bytes blob with the ANSI code page, as pywin32-ctypes does.
    """

    def __init__(self) -> None:
        self.entries: dict[str, dict[str, Any]] = {}

    def CredRead(self, TargetName: str, Type: int) -> dict[str, Any]:
        if TargetName not in self.entries:
            raise OSError(1168, "Element not found")
        return dict(self.entries[TargetName])

    def CredWrite(self, Credential: dict[str, Any], Flags: int) -> None:
        blob = Credential["CredentialBlob"]
        text = blob if isinstance(blob, str) else blob.decode("cp1252")
        stored = {**Credential, "CredentialBlob": text.encode("utf-16-le")}
        self.entries[Credential["TargetName"]] = stored

    def CredDelete(self, TargetName: str, Type: int) -> None:
        self.entries.pop(TargetName)


def _target(home: Path) -> str:
    return mcp_login.keyring_account(home) + ".codex"


@pytest.fixture
def homes(tmp_path: Path) -> tuple[Path, Path, FakeCredentials]:
    """A real Codex home with an encrypted MCP login, an empty private home and its key."""
    source, private = tmp_path / "codex", tmp_path / "private" / "codex-home"
    (source / "secrets").mkdir(parents=True)
    (source / "secrets" / "mcp_oauth.age").write_bytes(b"encrypted")
    private.mkdir(parents=True)
    credentials = FakeCredentials()
    credentials.CredWrite(
        {"TargetName": _target(source), "CredentialBlob": "file key", "Persist": 3}, 0
    )
    return source, private, credentials


def test_keyring_account_matches_codex(monkeypatch: pytest.MonkeyPatch) -> None:
    # Codex hashes Rust's canonical spelling, which carries the \\?\ prefix on Windows.
    monkeypatch.setattr(mcp_login.os.path, "realpath", lambda _path: r"C:\Users\alice\.codex")

    assert mcp_login.keyring_account(Path("unused")) == "secrets|0a09f70e1bf72236"


def test_private_home_reads_the_real_mcp_login_store(
    homes: tuple[Path, Path, FakeCredentials], tmp_path: Path
) -> None:
    source, private, credentials = homes
    record = tmp_path / "shares.json"

    mcp_login.share_mcp_login_store(private, source, credentials=credentials, record_path=record)

    assert (private / "secrets" / "mcp_oauth.age").read_bytes() == b"encrypted"
    shared = credentials.entries[_target(private)]
    # Byte-identical to the key Codex stored, so Codex reads the same passphrase.
    assert shared["CredentialBlob"] == credentials.entries[_target(source)]["CredentialBlob"]
    assert shared["UserName"] == mcp_login.keyring_account(private)
    assert shared["Persist"] == 3
    assert json.loads(record.read_text()) == {mcp_login.keyring_account(private): str(private)}


def test_an_empty_store_codex_left_in_the_private_home_is_replaced(
    homes: tuple[Path, Path, FakeCredentials], tmp_path: Path
) -> None:
    source, private, credentials = homes
    (private / "secrets").mkdir()

    mcp_login.share_mcp_login_store(
        private, source, credentials=credentials, record_path=tmp_path / "shares.json"
    )

    assert (private / "secrets" / "mcp_oauth.age").read_bytes() == b"encrypted"


def test_a_private_store_with_its_own_logins_is_left_alone(
    homes: tuple[Path, Path, FakeCredentials], tmp_path: Path
) -> None:
    source, private, credentials = homes
    (private / "secrets").mkdir()
    (private / "secrets" / "mcp_oauth.age").write_bytes(b"private login")

    mcp_login.share_mcp_login_store(
        private, source, credentials=credentials, record_path=tmp_path / "shares.json"
    )

    assert (private / "secrets" / "mcp_oauth.age").read_bytes() == b"private login"
    assert _target(private) not in credentials.entries


def test_nothing_is_shared_without_an_mcp_login(tmp_path: Path) -> None:
    source, private = tmp_path / "codex", tmp_path / "private"
    source.mkdir()
    private.mkdir()
    credentials = FakeCredentials()

    mcp_login.share_mcp_login_store(
        private, source, credentials=credentials, record_path=tmp_path / "shares.json"
    )

    assert not (private / "secrets").exists()
    assert credentials.entries == {}


def test_keys_of_deleted_private_homes_are_removed(
    homes: tuple[Path, Path, FakeCredentials], tmp_path: Path
) -> None:
    source, private, credentials = homes
    record = tmp_path / "shares.json"
    mcp_login.share_mcp_login_store(private, source, credentials=credentials, record_path=record)
    windows_links.remove_link(private / "secrets")
    shutil.rmtree(private)

    mcp_login.prune_shared_mcp_logins(credentials=credentials, record_path=record)

    assert list(credentials.entries) == [_target(source)]
    assert json.loads(record.read_text()) == {}


def test_the_key_of_a_half_removed_private_home_is_removed(
    homes: tuple[Path, Path, FakeCredentials], tmp_path: Path
) -> None:
    source, private, credentials = homes
    record = tmp_path / "shares.json"
    mcp_login.share_mcp_login_store(private, source, credentials=credentials, record_path=record)

    mcp_login.prune_shared_mcp_logins(credentials=credentials, record_path=record)
    assert _target(private) in credentials.entries

    windows_links.remove_link(private / "secrets")
    mcp_login.prune_shared_mcp_logins(credentials=credentials, record_path=record)
    assert list(credentials.entries) == [_target(source)]


def test_a_start_removes_only_a_few_old_keys(tmp_path: Path) -> None:
    accounts = [f"secrets|{number:016x}" for number in range(20)]
    credentials = FakeCredentials()
    credentials.entries = {f"{account}.codex": {} for account in accounts}
    record = tmp_path / "shares.json"
    record.write_text(json.dumps(dict.fromkeys(accounts, str(tmp_path / "gone"))))

    left = []
    for _ in range(3):
        mcp_login.prune_shared_mcp_logins(credentials=credentials, record_path=record)
        left.append(len(credentials.entries))

    assert left == [12, 4, 0]
    assert json.loads(record.read_text()) == {}


def test_a_missing_real_key_leaves_the_launch_alone(tmp_path: Path) -> None:
    source, private = tmp_path / "codex", tmp_path / "private"
    (source / "secrets").mkdir(parents=True)
    (source / "secrets" / "mcp_oauth.age").write_bytes(b"encrypted")
    private.mkdir()

    mcp_login.share_mcp_login_store(
        private, source, credentials=FakeCredentials(), record_path=tmp_path / "shares.json"
    )

    assert not (tmp_path / "shares.json").exists()


class _NotFound(OSError):
    winerror = 1168


class _MissingTolerantCredentials(FakeCredentials):
    def CredDelete(self, TargetName: str, Type: int) -> None:
        if TargetName not in self.entries:
            raise _NotFound("not found")
        super().CredDelete(TargetName, Type)


def test_share_is_recorded_before_the_key_is_written(
    homes: tuple[Path, Path, FakeCredentials], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source, private, _ = homes
    credentials = _MissingTolerantCredentials()
    credentials.entries.update(homes[2].entries)
    record = tmp_path / "shares.json"
    monkeypatch.setattr(
        credentials, "CredWrite", lambda *_args: (_ for _ in ()).throw(OSError("crash"))
    )

    mcp_login.share_mcp_login_store(private, source, credentials=credentials, record_path=record)

    account = mcp_login.keyring_account(private)
    assert json.loads(record.read_text()) == {account: str(private)}
    assert _target(private) not in credentials.entries
    shutil.rmtree(private, ignore_errors=True)
    mcp_login.prune_shared_mcp_logins(credentials=credentials, record_path=record)
    assert list(credentials.entries) == [_target(source)]
    assert json.loads(record.read_text()) == {}


def test_a_failed_record_replace_keeps_the_old_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    record = tmp_path / "shares.json"
    record.write_text('{"old": "kept"}', encoding="utf-8")

    def fail_replace(*_args: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(mcp_login.os, "replace", fail_replace)

    with pytest.raises(OSError):
        mcp_login._write_record(record, {"new": "value"})

    assert json.loads(record.read_text()) == {"old": "kept"}
    assert [path.name for path in tmp_path.iterdir()] == ["shares.json"]


def test_prune_never_deletes_malformed_or_source_accounts(
    homes: tuple[Path, Path, FakeCredentials], tmp_path: Path
) -> None:
    source, _private, _ = homes
    credentials = _MissingTolerantCredentials()
    gone = str(tmp_path / "gone")
    source_account = mcp_login.keyring_account(source)
    bad = "other-service|0123456789abcdef"
    for account in (source_account, bad):
        credentials.entries[account + ".codex"] = {}
    record = tmp_path / "shares.json"
    record.write_text(json.dumps({source_account: gone, bad: gone}), encoding="utf-8")

    mcp_login.prune_shared_mcp_logins(
        credentials=credentials, record_path=record, source_dir=source
    )

    assert set(credentials.entries) == {source_account + ".codex", bad + ".codex"}
    assert json.loads(record.read_text()) == {}
