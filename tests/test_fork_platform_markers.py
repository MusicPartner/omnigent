"""Guards the fork platform-marker registry against stale entries and hook regressions."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from tests import _fork_platform_markers as registry

REPO_ROOT = Path(__file__).resolve().parent.parent


class _FakeItem:
    def __init__(self, nodeid: str) -> None:
        self.nodeid = nodeid
        self.markers: list[pytest.Mark] = []

    def add_marker(self, marker: pytest.MarkDecorator) -> None:
        self.markers.append(marker.mark)

    def get_closest_marker(self, name: str) -> pytest.Mark | None:
        return next((mark for mark in self.markers if mark.name == name), None)

    def names(self) -> list[str]:
        return [m.name for m in self.markers]


def _defined_names(path: Path) -> set[str]:
    found: set[str] = set()

    def walk(node: ast.AST, prefix: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.ClassDef):
                found.add(f"{prefix}{child.name}")
                walk(child, f"{prefix}{child.name}::")
            elif isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                found.add(f"{prefix}{child.name}")

    walk(ast.parse(path.read_text(encoding="utf-8")), "")
    return found


@pytest.mark.parametrize("entry", registry.MARKER_ENTRIES, ids=lambda e: e.target)
def test_every_entry_resolves_to_a_real_test(entry: registry.MarkerEntry) -> None:
    file_part, _, test_part = entry.target.partition("::")
    path = REPO_ROOT / file_part
    assert path.is_file(), f"registry file is gone: {file_part}"
    if test_part:
        name = test_part.split("[", 1)[0]
        assert name in _defined_names(path), f"registry test is gone: {entry.target}"


def test_entries_are_unique_and_use_known_markers() -> None:
    targets = [(e.target, e.marker) for e in registry.MARKER_ENTRIES]
    assert len(targets) == len(set(targets))
    # "skip": an upstream test pinning behaviour the fork deliberately replaces everywhere.
    assert {e.marker for e in registry.MARKER_ENTRIES} <= {"posix_only", "windows_only", "skip"}


def test_hook_marks_matching_items_only() -> None:
    whole = registry.MARKER_ENTRIES[0].target
    single = next(e.target for e in registry.MARKER_ENTRIES if "::" in e.target)
    items = [
        _FakeItem(f"{whole}::test_any"),
        _FakeItem(f"{single}[param-1]"),
        _FakeItem(f"{single}_suffix"),
        _FakeItem("tests/unrelated.py::test_any"),
    ]
    registry.pytest_collection_modifyitems(items)  # type: ignore[arg-type]
    assert [i.names() for i in items] == [["posix_only"], ["posix_only"], [], []]


def test_parametrized_entry_marks_only_that_case(monkeypatch: pytest.MonkeyPatch) -> None:
    entry = registry.MarkerEntry("tests/example.py::test_mode[slow]", "posix_only", "example")
    monkeypatch.setattr(registry, "MARKER_ENTRIES", (entry,))
    items = [
        _FakeItem("tests/example.py::test_mode[slow]"),
        _FakeItem("tests/example.py::test_mode[fast]"),
        _FakeItem("tests/example.py::test_mode"),
    ]
    registry.pytest_collection_modifyitems(items)  # type: ignore[arg-type]
    assert [i.names() for i in items] == [["posix_only"], [], []]


def test_class_entry_marks_every_method_and_nothing_else(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entry = registry.MarkerEntry("tests/example.py::TestExample", "posix_only", "example")
    monkeypatch.setattr(registry, "MARKER_ENTRIES", (entry,))
    items = [
        _FakeItem("tests/example.py::TestExample::test_one"),
        _FakeItem("tests/example.py::TestExample::test_two[param-1]"),
        _FakeItem("tests/example.py::TestExampleOther::test_one"),
        _FakeItem("tests/example.py::test_module_level"),
    ]
    registry.pytest_collection_modifyitems(items)  # type: ignore[arg-type]
    assert [i.names() for i in items] == [["posix_only"], ["posix_only"], [], []]


@pytest.mark.parametrize(("os_name", "expected"), [("nt", "thread"), ("posix", "signal")])
def test_signal_timeouts_become_thread_timeouts_on_windows(
    monkeypatch: pytest.MonkeyPatch, os_name: str, expected: str
) -> None:
    from types import SimpleNamespace

    from tests import _fork_platform_markers

    monkeypatch.setattr(_fork_platform_markers.os, "name", os_name)
    own_markers = [pytest.mark.timeout(420, method="signal").mark]
    item = SimpleNamespace(
        own_markers=own_markers, get_closest_marker=lambda _name: own_markers[0]
    )

    _fork_platform_markers._thread_timeout_on_windows(item)  # type: ignore[arg-type]

    assert own_markers[0].args == (420,)
    assert own_markers[0].kwargs == {"method": expected}


def test_stale_home_data_dirs_are_swept_and_fresh_ones_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os
    import time

    from tests import _fork_platform_markers as markers

    monkeypatch.setattr(markers.Path, "home", classmethod(lambda cls: tmp_path))
    stale = tmp_path / "omnigent-pytest-stale"
    fresh = tmp_path / "omnigent-pytest-fresh"
    other = tmp_path / "keep-me"
    for path in (stale, fresh, other):
        path.mkdir()
    old = time.time() - 2 * 24 * 3600
    os.utime(stale, (old, old))
    os.utime(other, (old, old))

    markers._sweep_stale_home_data_dirs()

    assert not stale.exists()
    assert fresh.exists()
    assert other.exists()
