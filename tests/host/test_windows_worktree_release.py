"""Exiting runners leave a worktree before Windows removes it (fork patch)."""

from __future__ import annotations

import contextlib
import subprocess
import sys
import threading
import time
from pathlib import Path

import psutil
import pytest

from omnigent.host import windows_worktree_release as release


def _fake_runner(cwd: Path, module: str = "omnigent.runner._entry") -> subprocess.Popen[bytes]:
    # The trailing argument makes the command line look like an omnigent runner.
    return subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", module], cwd=cwd)


def _tree(runner: subprocess.Popen[bytes]) -> set[int]:
    # On Windows a venv python.exe is a launcher; its child interpreter holds the cwd.
    try:
        return {runner.pid, *(child.pid for child in psutil.Process(runner.pid).children(True))}
    except psutil.NoSuchProcess:
        return {runner.pid}


def _seen(runner: subprocess.Popen[bytes], folder: Path) -> bool:
    # A just-started process exposes its command line and cwd a moment later.
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if _tree(runner) & set(release.runners_in(str(folder))):
            return True
        time.sleep(0.1)
    return False


def _stop(runner: subprocess.Popen[bytes]) -> None:
    for pid in _tree(runner):
        with contextlib.suppress(psutil.NoSuchProcess):
            psutil.Process(pid).kill()
    runner.wait()


@pytest.mark.parametrize(
    "module", ["omnigent.runner._entry", "omnigent.runner.windows_pool_worker"]
)
def test_finds_only_runners_working_inside_the_folder(tmp_path: Path, module: str) -> None:
    worktree = tmp_path / "repo-worktrees" / "feature"
    worktree.mkdir(parents=True)
    runner = _fake_runner(worktree, module)
    try:
        assert _seen(runner, worktree)
        assert _tree(runner) & set(release.runners_in(str(tmp_path / "repo-worktrees")))
        assert release.runners_in(str(tmp_path / "repo-worktrees" / "feature-2")) == []
    finally:
        _stop(runner)


def test_waits_until_the_runner_exits(tmp_path: Path) -> None:
    runner = _fake_runner(tmp_path)
    assert _seen(runner, tmp_path)
    stopper = threading.Timer(0.5, _stop, args=(runner,))
    stopper.start()
    try:
        assert release.wait_for_runners_to_leave(str(tmp_path), timeout=10) == []
    finally:
        stopper.cancel()
        _stop(runner)


def test_gives_up_after_the_timeout(tmp_path: Path) -> None:
    runner = _fake_runner(tmp_path)
    try:
        assert _seen(runner, tmp_path)
        assert _tree(runner) & set(release.wait_for_runners_to_leave(str(tmp_path), timeout=0.2))
    finally:
        _stop(runner)


def test_stops_a_runner_left_in_the_folder(tmp_path: Path) -> None:
    runner = _fake_runner(tmp_path)
    try:
        assert _seen(runner, tmp_path)
        assert release.stop_runners_in(str(tmp_path)) == []
        assert runner.wait(timeout=10) is not None
    finally:
        _stop(runner)


@pytest.mark.parametrize(
    ("windows", "left", "expected"),
    [
        (True, [], ["wait", "remove"]),
        (True, [42], ["wait", "stop", "remove"]),
        (False, [42], ["remove"]),
    ],
)
def test_remove_stops_leftover_runners_only_on_windows(
    monkeypatch: pytest.MonkeyPatch, windows: bool, left: list[int], expected: list[str]
) -> None:
    calls: list[str] = []
    monkeypatch.setattr(release, "IS_WINDOWS", windows)
    monkeypatch.setattr(
        release, "wait_for_runners_to_leave", lambda path: calls.append("wait") or left
    )
    monkeypatch.setattr(release, "stop_runners_in", lambda path: calls.append("stop") or [])
    remove = release.wrap_remove_worktree(lambda **kwargs: calls.append("remove"))
    remove(worktree_path="C:\w", branch="b", delete_branch=True)
    assert calls == expected


def test_runner_stopped_for_cleanup_is_untracked_as_an_intentional_stop(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from types import SimpleNamespace

    from omnigent.host.connect import _RunnerHandle

    class _Proc:
        def __init__(self, pid: int) -> None:
            self.pid = pid

    stopping = _RunnerHandle(proc=_Proc(11), log_path=tmp_path / "a.log")  # type: ignore[arg-type]
    other = _RunnerHandle(proc=_Proc(22), log_path=tmp_path / "b.log")  # type: ignore[arg-type]
    host = SimpleNamespace(_runners={"runner_a": stopping, "runner_b": other})
    fake_process = SimpleNamespace(
        pid=11, children=lambda recursive: [], terminate=lambda: None, kill=lambda: None
    )
    monkeypatch.setattr(release, "runners_in", lambda folder: [11])
    monkeypatch.setattr(release.psutil, "Process", lambda pid: fake_process)
    monkeypatch.setattr(release.psutil, "wait_procs", lambda procs, timeout: ([], []))
    monkeypatch.setattr(release, "wait_for_runners_to_leave", lambda folder, timeout: [])

    token = release._removing_host.set(host)  # type: ignore[arg-type]
    try:
        release.stop_runners_in(str(tmp_path))
    finally:
        release._removing_host.reset(token)

    assert host._runners == {"runner_b": other}
    assert stopping.stop_requested and not other.stop_requested
