"""A Windows test run ends without processes of its own servers and runners."""

from __future__ import annotations

import os
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests._helpers.windows_orphans import stop_processes_of

pytestmark = pytest.mark.windows_only


@pytest.fixture
def sleeper() -> Iterator[object]:
    started: list[subprocess.Popen[bytes]] = []

    def start(data: Path) -> subprocess.Popen[bytes]:
        process = subprocess.Popen(
            [sys.executable, "-c", "import time; print('up', flush=True); time.sleep(60)"],
            env={**os.environ, "OMNIGENT_DATA_DIR": str(data)},
            stdout=subprocess.PIPE,
        )
        started.append(process)
        assert process.stdout is not None
        process.stdout.readline()
        return process

    yield start
    for process in started:
        process.kill()
        process.communicate()


def test_only_processes_of_this_run_are_stopped(sleeper, tmp_path: Path) -> None:
    began = time.time()
    ours = sleeper(tmp_path / "run" / "data")
    # Same first letters, another folder: another run's process.
    other = sleeper(tmp_path / "run-2" / "data")

    stopped = stop_processes_of(tmp_path / "run", since=began)

    assert ours.wait(timeout=10) != 0
    assert any(str(ours.pid) in name for name in stopped)
    assert other.poll() is None


def test_a_process_older_than_the_run_is_left_alone(sleeper, tmp_path: Path) -> None:
    older = sleeper(tmp_path / "data")
    assert stop_processes_of(tmp_path, since=time.time() + 60) == []
    assert older.poll() is None
