"""The load test stops a simulated host and its terminal servers without process groups."""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import psutil
import pytest

from tests._helpers.polling import poll_until

_PATH = Path(__file__).resolve().parents[1] / "dev" / "loadtest" / "fork_windows_teardown.py"
_SPEC = importlib.util.spec_from_file_location("fork_windows_teardown", _PATH)
assert _SPEC is not None and _SPEC.loader is not None
teardown = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(teardown)

_SLEEP = "import time; time.sleep(60)"


@pytest.mark.parametrize(
    ("has_killpg", "exit_code"),
    [(True, None), (False, 0)],
    ids=["process-groups", "host-already-exited"],
)
def test_nothing_is_terminated_when_there_is_nothing_to_do(
    monkeypatch: pytest.MonkeyPatch, has_killpg: bool, exit_code: int | None
) -> None:
    if has_killpg:
        monkeypatch.setattr(os, "killpg", lambda *_args: None, raising=False)
    else:
        monkeypatch.delattr(os, "killpg", raising=False)
    monkeypatch.setattr(teardown, "_terminate_tree", pytest.fail)
    monkeypatch.setattr(teardown, "_terminate_matching", pytest.fail)

    class _Host:
        def poll(self) -> int | None:
            return exit_code

    teardown.stop_windows_host(_Host(), "workspace")
    teardown.stop_windows_host(None, "workspace")


def test_the_host_tree_and_detached_workspace_processes_are_stopped(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delattr(os, "killpg", raising=False)
    pid_file = tmp_path / "child.pid"
    spawn_child = (
        "import pathlib, subprocess, sys, time\n"
        f"child = subprocess.Popen([sys.executable, '-c', {_SLEEP!r}])\n"
        f"pathlib.Path({str(pid_file)!r}).write_text(f'{{child.pid}}\\n')\n"
        "time.sleep(60)\n"
    )
    host = subprocess.Popen([sys.executable, "-c", spawn_child])
    detached = subprocess.Popen([sys.executable, "-c", _SLEEP, str(tmp_path)])
    try:
        poll_until(
            lambda: pid_file.exists() and pid_file.read_text().endswith("\n"),
            timeout_s=30,
            interval_s=0.05,
        )
        child = int(pid_file.read_text())

        teardown.stop_windows_host(host, str(tmp_path))

        assert host.poll() is not None
        assert detached.wait(timeout=10) is not None
        poll_until(lambda: not psutil.pid_exists(child), timeout_s=10, interval_s=0.05)
    finally:
        for process in (host, detached):
            process.kill()
            process.wait()
