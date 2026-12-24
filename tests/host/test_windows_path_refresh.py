"""Runner PATH refresh from the Windows registry (fork feature)."""

from __future__ import annotations

import os

import pytest

from omnigent.host import windows_path_refresh as refresh

SEP = os.pathsep


def _join(*entries: str) -> str:
    return SEP.join(entries)


def test_merge_orders_process_then_user_then_machine() -> None:
    merged = refresh.merged_windows_path(_join("p1", "p2"), _join("u1"), _join("m1"))

    assert merged == _join("p1", "p2", "u1", "m1")


@pytest.mark.windows_only
def test_merge_dedupes_ignoring_case_quotes_and_trailing_slash() -> None:
    merged = refresh.merged_windows_path(
        _join("C:\\Tools\\"),
        _join('"c:\\tools"', "C:\\New"),
        _join("c:\\new\\", "C:\\Machine"),
    )

    assert merged == _join("C:\\Tools\\", "C:\\New", "C:\\Machine")


def test_merge_skips_empty_entries() -> None:
    assert refresh.merged_windows_path(_join("a", "", " "), "", _join("", "b")) == _join("a", "b")


def test_refresh_keeps_one_path_key_and_other_vars(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(refresh, "read_registry_paths", lambda: ("U", "M"))

    env = refresh.refresh_path_in_env({"Path": "P", "OTHER": "1"})

    assert env == {"Path": _join("P", "U", "M"), "OTHER": "1"}


def test_refresh_leaves_env_without_path_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(refresh, "read_registry_paths", lambda: ("U", "M"))

    assert refresh.refresh_path_in_env({"A": "1"}) == {"A": "1"}


def test_refresh_falls_back_when_registry_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail() -> tuple[str, str]:
        raise OSError("registry unavailable")

    monkeypatch.setattr(refresh, "read_registry_paths", fail)

    assert refresh.refresh_path_in_env({"PATH": "P"}) == {"PATH": "P"}


def test_wrapper_is_noop_off_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(refresh, "IS_WINDOWS", False)
    monkeypatch.setattr(refresh, "read_registry_paths", lambda: ("U", "M"))

    wrapped = refresh.wrap_build_runner_env(lambda: {"PATH": "P"})

    assert wrapped() == {"PATH": "P"}


def test_wrapper_refreshes_on_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(refresh, "IS_WINDOWS", True)
    monkeypatch.setattr(refresh, "read_registry_paths", lambda: ("U", "M"))

    wrapped = refresh.wrap_build_runner_env(lambda: {"PATH": "P"})

    assert wrapped() == {"PATH": _join("P", "U", "M")}


@pytest.mark.skipif(os.name != "nt", reason="reads the Windows registry")
def test_registry_read_returns_expanded_strings() -> None:
    user_path, machine_path = refresh.read_registry_paths()

    assert "%" not in machine_path.replace("%%", "") or machine_path == ""
    assert isinstance(user_path, str)
