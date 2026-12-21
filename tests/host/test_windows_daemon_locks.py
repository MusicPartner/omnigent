"""Host daemon locks exclude other processes on Windows, and a held settings file loses nothing."""

from __future__ import annotations

import contextlib
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import psutil
import pytest

from omnigent import windows_daemon_locks
from omnigent._fork.central_settings import state as central_state
from omnigent.host import maintenance
from omnigent.host.daemon_lifecycle import (
    DaemonLifecycleLock,
    daemon_record_path,
    record_flock_is_held,
    workspace_lock_path,
)

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows locking")

_HOLDER = """
import sys
from pathlib import Path
from omnigent.host.daemon_lifecycle import DaemonLifecycleLock
lock = DaemonLifecycleLock.for_target("local", base_dir=Path(sys.argv[1]))
print("held" if lock.acquire() else "refused", flush=True)
sys.stdin.readline()
"""


def _kill_tree(process: subprocess.Popen[str]) -> None:
    """Kill the holder and any interpreter the venv launcher spawned for it."""
    with contextlib.suppress(psutil.NoSuchProcess):
        root = psutil.Process(process.pid)
        for child in root.children(recursive=True):
            child.kill()
        root.kill()
    process.wait(timeout=10)


def test_acquire_locks_a_sidecar_and_leaves_the_record_alone(tmp_path: Path) -> None:
    record = daemon_record_path("local", base_dir=tmp_path)
    record.parent.mkdir(parents=True)
    record.write_text(json.dumps({"pid": 1}))
    first = DaemonLifecycleLock.for_target("local", base_dir=tmp_path, pid=1)
    second = DaemonLifecycleLock.for_target("local", base_dir=tmp_path, pid=2)

    assert first.try_acquire() is True
    assert first.try_acquire() is True
    assert second.try_acquire() is False
    assert record_flock_is_held(record) is True
    assert json.loads(record.read_text())["pid"] == 1
    record.unlink()  # the record itself is never locked
    record.write_text(json.dumps({"pid": 1}))
    # The sidecar is not a "*.json" record, so read_daemon_records never parses it.
    assert [path.name for path in record.parent.glob("*.json")] == [record.name]
    assert len(list(record.parent.glob("*.lock"))) == 1

    first.release()
    assert record_flock_is_held(record) is False
    assert second.try_acquire() is True
    second.release()


def test_acquire_works_before_the_record_exists_and_probe_needs_a_record(tmp_path: Path) -> None:
    lock = DaemonLifecycleLock.for_target("local", base_dir=tmp_path)
    record = daemon_record_path("local", base_dir=tmp_path)

    assert record_flock_is_held(record) is None
    assert lock.acquire() is True
    assert not record.exists()
    lock.release()


def test_workspace_lock_excludes_a_second_holder(tmp_path: Path) -> None:
    host_id = "11111111-1111-1111-1111-111111111111"
    first = DaemonLifecycleLock.for_workspace(host_id, "123", base_dir=tmp_path)
    second = DaemonLifecycleLock.for_workspace(host_id, "123", base_dir=tmp_path)

    assert first.try_acquire() is True
    assert second.try_acquire() is False
    assert workspace_lock_path(host_id, "123", base_dir=tmp_path).parent.exists()
    first.release()
    assert second.try_acquire() is True
    second.release()


def test_another_process_holding_the_lock_excludes_us_until_it_exits(tmp_path: Path) -> None:
    holder = subprocess.Popen(
        [sys.executable, "-c", _HOLDER, str(tmp_path)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
        env={**os.environ, "PYTHONPATH": str(Path(__file__).parents[2])},
    )
    try:
        assert holder.stdout is not None
        assert holder.stdout.readline().strip() == "held"
        ours = DaemonLifecycleLock.for_target("local", base_dir=tmp_path)
        assert ours.try_acquire() is False
        record = daemon_record_path("local", base_dir=tmp_path)
        record.write_text("{}")
        assert record_flock_is_held(record) is True
        _kill_tree(holder)  # a dead owner must free the lock without cleaning up
        assert ours.try_acquire() is True
        ours.release()
    finally:
        _kill_tree(holder)


def test_maintenance_lock_reports_busy_while_held(tmp_path: Path) -> None:
    path = tmp_path / "maintenance.lock"
    with maintenance._maintenance_lock(path) as first:
        assert first == "acquired"
        with maintenance._maintenance_lock(path) as second:
            assert second == "busy"
    with maintenance._maintenance_lock(path) as third:
        assert third == "acquired"


def test_maintenance_lock_failure_is_reported_not_raised(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def deny(_path: Path) -> None:
        raise PermissionError("read-only data directory")

    monkeypatch.setattr(windows_daemon_locks, "_try_lock", deny)
    with maintenance._maintenance_lock(tmp_path / "maintenance.lock") as outcome:
        assert outcome == "failed"


def test_monitor_poll_survives_a_record_delete_after_retry(tmp_path: Path) -> None:
    lock = DaemonLifecycleLock.for_target("local", base_dir=tmp_path, pid=os.getpid())
    record = daemon_record_path("local", base_dir=tmp_path)
    record.parent.mkdir(parents=True)
    record.write_text(json.dumps({"pid": os.getpid()}))
    assert lock.still_owner() is True
    for _ in range(20):
        try:
            record.unlink()
            break
        except PermissionError:
            time.sleep(0.01)
    assert lock.still_owner() is False


def test_settings_update_survives_another_process_holding_the_file_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / central_state.APPLIED_FILE_NAME
    monkeypatch.setattr(central_state, "_applied_path", lambda: target)
    setting = next(item for item in central_state.registry.settings() if item.host_delivered)
    value = setting.normalize(setting.default_value)
    central_state._write_applied_file({})

    writer = threading.Thread(
        target=central_state._write_applied_file, args=({setting.name: value},)
    )
    with target.open("rb"):  # a reader holding the file open blocks a bare os.replace
        writer.start()
        # custom-lint: disable-next=sleep-then-assert -- proves the writer is still waiting
        time.sleep(0.3)
        assert writer.is_alive()  # waiting out the sharing violation, not dropping the update
    writer.join(timeout=10)

    assert not writer.is_alive()
    assert central_state._read_applied_file() == {setting.name: value}
