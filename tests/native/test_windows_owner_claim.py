"""Windows owner claims record the creation time so a reused PID is not trusted."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from omnigent.native import owner_claim, windows_owner_claim


def _upstream(function):
    # The fork patch registry may already have wrapped the module attribute.
    return getattr(function, "__fork_original__", function)


_write = windows_owner_claim.wrap_write_owner_claim(_upstream(owner_claim.write_owner_claim))
_read = windows_owner_claim.wrap_read_owner_claim(_upstream(owner_claim.read_owner_claim))
_gone = windows_owner_claim.wrap_owner_is_gone(_upstream(owner_claim.owner_is_gone))


@pytest.fixture
def windows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(windows_owner_claim, "IS_WINDOWS", True)
    monkeypatch.setattr(owner_claim, "current_pid_namespace", lambda: "none")
    monkeypatch.setattr(owner_claim, "current_boot_id", lambda: None)
    monkeypatch.setattr(owner_claim, "IS_LINUX", False)


def _claim(create_time: float | None) -> windows_owner_claim.TimedOwnerClaim:
    return windows_owner_claim.TimedOwnerClaim(123, "none", None, create_time)


def test_round_trip_records_creation_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, windows: None
) -> None:
    monkeypatch.setattr(windows_owner_claim, "_current_create_time", lambda pid: 1000.5)
    _write(tmp_path)
    claim = _read(tmp_path)
    assert claim is not None
    assert claim.pid == os.getpid()
    assert claim.create_time == 1000.5
    # The upstream reader tolerates the extra field.
    plain = owner_claim.read_owner_claim(tmp_path)
    assert plain is not None
    assert plain.pid == os.getpid()


def test_unreadable_creation_time_writes_plain_claim(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, windows: None
) -> None:
    monkeypatch.setattr(windows_owner_claim, "_current_create_time", lambda pid: None)
    _write(tmp_path)
    claim = _read(tmp_path)
    assert claim is not None
    assert getattr(claim, "create_time", None) is None


def test_old_claim_without_creation_time_keeps_pid_only_answer(
    tmp_path: Path, windows: None
) -> None:
    (tmp_path / "owner.pid").write_text("123\npid_ns=none\n", encoding="utf-8")
    claim = _read(tmp_path)
    assert claim is not None
    assert getattr(claim, "create_time", None) is None
    assert _gone(claim, process_alive=lambda pid: True) is False
    assert _gone(claim, process_alive=lambda pid: False) is True


@pytest.mark.parametrize(
    ("alive", "current", "gone"),
    [
        (True, 1000.0, False),
        (True, 1000.4, False),
        (True, 2000.0, True),
        (True, None, False),
        (False, None, True),
    ],
)
def test_owner_is_gone_compares_creation_time(
    monkeypatch: pytest.MonkeyPatch,
    windows: None,
    alive: bool,
    current: float | None,
    gone: bool,
) -> None:
    monkeypatch.setattr(windows_owner_claim, "_current_create_time", lambda pid: current)
    assert _gone(_claim(1000.0), process_alive=lambda pid: alive) is gone


def test_noop_off_windows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(windows_owner_claim, "IS_WINDOWS", False)

    def fail(pid: int) -> float | None:
        raise AssertionError("creation time must not be read off Windows")

    monkeypatch.setattr(windows_owner_claim, "_current_create_time", fail)
    _write(tmp_path)
    assert "create_time" not in (tmp_path / "owner.pid").read_text(encoding="utf-8")
    monkeypatch.setattr(owner_claim, "current_pid_namespace", lambda: "ns")
    monkeypatch.setattr(owner_claim, "current_boot_id", lambda: "boot")
    assert _gone(owner_claim.OwnerClaim(1, "ns", "boot"), process_alive=lambda pid: True) is False
