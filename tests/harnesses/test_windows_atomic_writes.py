"""Native-harness state replaces survive another process briefly holding the target open."""

from __future__ import annotations

import importlib
import json
import operator
import os
import time
from pathlib import Path

import pytest

from omnigent import windows_file_locks
from omnigent._fork import patches, windows_atomic_writes
from omnigent.harnesses.claude_native import forwarder, status

patches.install()


@pytest.fixture
def windows_replace(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Treat the host as Windows and record the retry sleeps instead of waiting."""
    sleeps: list[float] = []
    monkeypatch.setattr(windows_file_locks, "IS_WINDOWS", True)
    monkeypatch.setattr(windows_file_locks.time, "sleep", sleeps.append)
    return sleeps


@pytest.mark.parametrize(("module_name", "attribute"), windows_atomic_writes._ATOMIC_WRITERS)
def test_every_listed_writer_is_wrapped(module_name: str, attribute: str) -> None:
    writer = operator.attrgetter(attribute)(importlib.import_module(module_name))
    assert hasattr(writer, patches._ORIGINAL_ATTR)


def test_forwarder_state_write_retries_a_blocked_replace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, windows_replace: list[float]
) -> None:
    real_replace = forwarder.os.replace
    failures = iter([True, True, True])

    def flaky_replace(source: object, destination: object) -> None:
        if next(failures, False):
            raise PermissionError(5, "Access is denied")
        real_replace(source, destination)

    monkeypatch.setattr(forwarder.os, "replace", flaky_replace)
    target = tmp_path / ".hook_forwarder.json"
    forwarder._write_json_atomic(target, {"offset": 7})
    assert json.loads(target.read_text(encoding="utf-8")) == {"offset": 7}
    assert len(windows_replace) == 3
    assert [path.name for path in tmp_path.iterdir()] == [".hook_forwarder.json"]


def test_forwarder_state_write_surfaces_a_replace_that_never_succeeds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, windows_replace: list[float]
) -> None:
    def always_denied(source: object, destination: object) -> None:
        raise PermissionError(5, "Access is denied")

    monkeypatch.setattr(forwarder.os, "replace", always_denied)
    with pytest.raises(PermissionError):
        forwarder._write_json_atomic(tmp_path / ".hook_forwarder.json", {"offset": 7})
    assert len(windows_replace) == windows_file_locks._REPLACE_ATTEMPTS - 1
    assert list(tmp_path.iterdir()) == []


def test_status_record_write_retries_a_blocked_replace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, windows_replace: list[float]
) -> None:
    real_replace = status.os.replace
    failures = iter([True])

    def flaky_replace(source: object, destination: object) -> None:
        if next(failures, False):
            raise PermissionError(5, "Access is denied")
        real_replace(source, destination)

    monkeypatch.setattr(status.os, "replace", flaky_replace)
    status._write_record_atomic(tmp_path, {"used": 1})
    assert json.loads((tmp_path / status._CONTEXT_FILE).read_text(encoding="utf-8")) == {"used": 1}
    assert len(windows_replace) == 1


def test_a_write_removes_what_a_crash_left_and_nothing_else(tmp_path: Path) -> None:
    target = tmp_path / "auth.json"
    old = time.time() - 3600
    kept = [f".auth.json.{'a' * 32}.tmp", ".auth.json.other.tmp", f".other.json.{'b' * 32}.tmp"]
    for name in (f".auth.json.{'c' * 32}.tmp", *kept):
        (tmp_path / name).write_text("sign-in", encoding="utf-8")
        os.utime(tmp_path / name, (old, old))
    os.utime(tmp_path / kept[0])  # another writer's, a moment ago

    windows_file_locks.write_text_atomically(target, "new")

    assert sorted(path.name for path in tmp_path.iterdir()) == sorted([*kept, "auth.json"])


def test_a_state_file_in_a_folder_that_refuses_new_files_fails_at_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``tempfile`` tries other names there on Windows, practically forever."""
    real_open = os.open
    refused: list[str] = []

    def refuse_new_files(path: object, *args: object, **kwargs: object) -> int:
        if Path(str(path)).parent != tmp_path:
            return real_open(path, *args, **kwargs)  # type: ignore[arg-type]
        refused.append(str(path))
        assert len(refused) < 5, "tries one name after the other"
        raise PermissionError(13, "Permission denied", str(path))

    monkeypatch.setattr(os, "open", refuse_new_files)

    with pytest.raises(PermissionError):
        windows_file_locks.write_json_with_retry(tmp_path / "state.json", {"offset": 7})
    assert len(refused) == 1
