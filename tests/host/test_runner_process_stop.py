"""Runner process-tree stop routing for the Windows host shutdown decorator."""

from __future__ import annotations

import importlib
import subprocess
import sys
import types
from collections.abc import Callable
from typing import Any

import pytest

from omnigent.host import runner_process_stop
from omnigent.host.runner_process_stop import stop_runner_process_tree, windows_runner_stop

SHUTDOWN_MODULE = "omnigent.inner.windows_process_shutdown"


@pytest.fixture
def shutdown_module(monkeypatch: pytest.MonkeyPatch) -> types.ModuleType:
    """Return the shutdown module, injecting a fake if the real one cannot be imported."""
    try:
        return importlib.import_module(SHUTDOWN_MODULE)
    except ImportError:
        fake = types.ModuleType(SHUTDOWN_MODULE)
        fake.stop_processes = lambda processes, **_: True  # type: ignore[attr-defined]
        monkeypatch.setitem(sys.modules, SHUTDOWN_MODULE, fake)
        return fake


@pytest.mark.parametrize("windows", [False, True], ids=["posix", "windows"])
def test_windows_runner_stop_routes_by_platform(
    monkeypatch: pytest.MonkeyPatch, windows: bool
) -> None:
    """The wrapper defers to ``stop`` off Windows and to the tree stopper on Windows."""
    calls: list[tuple[str, Any]] = []

    def stop(proc: Any) -> None:
        calls.append(("stop", proc))

    def stop_tree(proc: Any) -> None:
        calls.append(("tree", proc))

    monkeypatch.setattr(runner_process_stop, "IS_WINDOWS", windows)
    monkeypatch.setattr(runner_process_stop, "stop_runner_process_tree", stop_tree)
    wrapped: Callable[[Any], None] = windows_runner_stop(stop)
    sentinel = object()

    wrapped(sentinel)

    expected = ("tree", sentinel) if windows else ("stop", sentinel)
    assert calls == [expected]
    assert wrapped.__name__ == stop.__name__


def test_stop_runner_process_tree_rejects_non_popen(shutdown_module: types.ModuleType) -> None:
    """Only a direct ``Popen`` handle can be stopped as a process tree."""
    with pytest.raises(RuntimeError, match="requires a direct process handle"):
        stop_runner_process_tree(object())  # type: ignore[arg-type]


def test_stop_runner_process_tree_succeeds_when_tree_stops(
    monkeypatch: pytest.MonkeyPatch, shutdown_module: types.ModuleType
) -> None:
    """A stopped tree is reported as success and the handle is passed through."""
    proc = object.__new__(subprocess.Popen)
    proc.pid = 123
    seen: list[list[Any]] = []

    def fake_stop_processes(processes: list[Any], **_: Any) -> bool:
        seen.append(processes)
        return True

    monkeypatch.setattr(shutdown_module, "stop_processes", fake_stop_processes)

    stop_runner_process_tree(proc)

    assert seen == [[proc]]


def test_stop_runner_process_tree_raises_when_tree_survives(
    monkeypatch: pytest.MonkeyPatch, shutdown_module: types.ModuleType
) -> None:
    """A tree that does not stop raises with the runner pid in the message."""
    proc = object.__new__(subprocess.Popen)
    proc.pid = 123
    monkeypatch.setattr(shutdown_module, "stop_processes", lambda processes, **_: False)

    with pytest.raises(RuntimeError, match="pid=123"):
        stop_runner_process_tree(proc)
