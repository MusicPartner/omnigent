"""Login tokens are stored with an owner-only DACL on Windows."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from omnigent import windows_auth_tokens


class _RecordingAcl:
    """Stands in for the Windows owner ACL; writes plain files and records calls."""

    def __init__(self, *, fail_write: bool = False) -> None:
        self.fail_write = fail_write
        self.directories: list[Path] = []
        self.files: list[Path] = []

    def create_directory(self, path: Path) -> None:
        self.directories.append(path)
        path.mkdir()

    def write_file(self, path: Path, data: bytes) -> None:
        self.files.append(path)
        path.write_bytes(data)
        if self.fail_write:
            raise OSError("access check failed")


def test_private_writer_creates_missing_dir_and_replaces_atomically(tmp_path: Path) -> None:
    acl = _RecordingAcl()
    path = tmp_path / "data" / "auth_tokens.json"
    windows_auth_tokens.write_private_tokens_file(path, {"http://a": {"token": "1"}}, acl)
    windows_auth_tokens.write_private_tokens_file(path, {"http://a": {"token": "2"}}, acl)

    assert acl.directories == [path.parent]
    assert json.loads(path.read_text(encoding="utf-8")) == {"http://a": {"token": "2"}}
    assert [file.parent for file in acl.files] == [path.parent, path.parent]
    assert list(path.parent.iterdir()) == [path]


def test_private_writer_fails_closed_and_removes_temp(tmp_path: Path) -> None:
    path = tmp_path / "auth_tokens.json"
    with pytest.raises(OSError, match="owner-only access"):
        windows_auth_tokens.write_private_tokens_file(path, {}, _RecordingAcl(fail_write=True))
    assert list(tmp_path.iterdir()) == []


def test_wrapper_keeps_original_writer_off_windows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[tuple[Path, dict[str, object]]] = []
    monkeypatch.setattr(windows_auth_tokens, "IS_WINDOWS", False)
    writer = windows_auth_tokens.wrap_write_tokens_file(
        lambda path, data: calls.append((path, data))
    )
    writer(tmp_path / "auth_tokens.json", {"k": {}})
    assert calls == [(tmp_path / "auth_tokens.json", {"k": {}})]


@pytest.mark.windows_only
def test_cli_auth_token_file_has_protected_owner_only_acl(tmp_path: Path) -> None:
    from omnigent import cli_auth
    from omnigent.inner.claude_sdk_key_file import _WindowsOwnerAcl

    path = tmp_path / "auth_tokens.json"
    cli_auth._write_tokens_file(path, {"http://a": {"token": "1"}})

    _WindowsOwnerAcl().verify(path, directory=False)
    assert json.loads(path.read_text(encoding="utf-8")) == {"http://a": {"token": "1"}}


def test_private_writer_retries_while_a_reader_holds_the_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_replace = windows_auth_tokens.replace_with_retry.__globals__["os"].replace
    attempts: list[int] = []

    def flaky_replace(source: str, target: Path) -> None:
        attempts.append(1)
        if len(attempts) == 1:
            raise PermissionError("held by a reader")
        real_replace(source, target)

    monkeypatch.setattr("omnigent.windows_file_locks.os.replace", flaky_replace)
    monkeypatch.setattr("omnigent.windows_file_locks.time.sleep", lambda seconds: None)
    path = tmp_path / "auth_tokens.json"
    windows_auth_tokens.write_private_tokens_file(path, {"k": 1}, _RecordingAcl())
    assert len(attempts) == 2
    assert json.loads(path.read_text(encoding="utf-8")) == {"k": 1}
