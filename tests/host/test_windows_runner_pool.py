"""Pool of pre-started runner processes: handoff, refill, idle timeout, shutdown."""

from __future__ import annotations

import asyncio
import io
import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from omnigent.host import windows_daemon
from omnigent.host import windows_runner_pool as pool_module
from omnigent.host.windows_runner_pool import RunnerPool
from omnigent.runner import windows_pool_worker

# Worker that only waits for stdin to close, so pool mechanics need no imports.
_IDLE_WORKER = [sys.executable, "-c", "import sys; sys.stdin.read()"]
# Real worker protocol with a stand-in entry point that reports what it received.
_ECHO_WORKER = [
    sys.executable,
    "-P",
    "-c",
    "import os, sys\n"
    "from omnigent.runner import windows_pool_worker as worker\n"
    "worker.serve(30.0, preload=lambda: None, entry=lambda: print(\n"
    "    'marker', os.environ.get('POOL_MARK'), os.getcwd(),\n"
    "    'SECRET' in os.environ, flush=True))\n",
]


def _wait_until(condition: Any, timeout_s: float = 20.0) -> None:
    deadline = time.monotonic() + timeout_s
    while not condition():
        assert time.monotonic() < deadline, "condition not reached in time"
        time.sleep(0.05)


def _idle_pids(pool: RunnerPool) -> list[int]:
    return [worker.pid for worker, _ in pool._idle]


@pytest.fixture
def make_pool():
    pools: list[RunnerPool] = []

    def factory(size: int = 1, **kwargs: Any) -> RunnerPool:
        kwargs.setdefault("worker_command", _IDLE_WORKER)
        kwargs.setdefault("refill_delay_s", 0.0)
        pool = RunnerPool(size, **kwargs)
        pools.append(pool)
        return pool

    yield factory
    for pool in pools:
        pool.close()


def test_wait_for_handoff_returns_the_payload() -> None:
    stream = io.StringIO('{"cwd": "x"}\n')
    assert windows_pool_worker.wait_for_handoff(stream, 5.0) == {"cwd": "x"}


@pytest.mark.parametrize("text", ["", "\n", "not json\n", "[1]\n"])
def test_wait_for_handoff_rejects_eof_and_bad_lines(text: str) -> None:
    assert windows_pool_worker.wait_for_handoff(io.StringIO(text), 5.0) is None


def test_wait_for_handoff_gives_up_after_the_idle_timeout() -> None:
    read_fd, write_fd = os.pipe()
    with os.fdopen(read_fd, encoding="utf-8") as reader:
        start = time.monotonic()
        assert windows_pool_worker.wait_for_handoff(reader, 0.2) is None
        assert time.monotonic() - start < 5.0
        os.close(write_fd)


def test_pool_is_off_unless_enabled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("omnigent._platform.IS_WINDOWS", True)
    assert pool_module.pool_from_env({}) is None
    assert pool_module.pool_from_env({"OMNIGENT_FEATURES": "runner_pool,-runner_pool"}) is None
    # The removed on/off variable no longer starts a pool.
    assert pool_module.pool_from_env({"OMNIGENT_RUNNER_POOL": "1"}) is None


def test_pool_from_env_reads_and_clamps_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("omnigent._platform.IS_WINDOWS", True)
    pool = pool_module.pool_from_env(
        {
            "OMNIGENT_FEATURES": "runner_pool",
            pool_module.POOL_SIZE_ENV_VAR: "99",
            pool_module.POOL_IDLE_ENV_VAR: "not a number",
        }
    )
    assert pool is not None
    assert pool._size == pool_module.MAX_POOL_SIZE
    assert pool._idle_s == pool_module.DEFAULT_IDLE_S


@pytest.mark.parametrize(
    ("config", "features", "size"),
    [
        ("", "", None),
        ("", "runner_pool", 1),
        # Without the feature no setting starts a pool.
        ("host:\n  runner_pool: true\n", "", None),
        ("host:\n  runner_pool: 2\n", "", None),
        ("host:\n  runner_pool: true\n", "runner_pool", 1),
        ("host:\n  runner_pool: 2\n", "runner_pool", 2),
        ("host:\n  runner_pool: 99\n", "runner_pool", pool_module.MAX_POOL_SIZE),
        ("host:\n  runner_pool: false\n", "runner_pool", None),
        ("host:\n  runner_pool: 0\n", "runner_pool", None),
        # What cannot be read counts as not set.
        ("host:\n  runner_pool: many\n", "runner_pool", 1),
        ("host: [", "runner_pool", 1),
        ("- a list\n", "runner_pool", 1),
    ],
)
def test_the_hosts_setting_turns_the_feature_off_or_says_how_many(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, config: str, features: str, size: int | None
) -> None:
    monkeypatch.setattr("omnigent._platform.IS_WINDOWS", True)
    monkeypatch.setenv("OMNIGENT_CONFIG_HOME", str(tmp_path))
    (tmp_path / "config.yaml").write_text(config, encoding="utf-8")

    pool = pool_module.pool_from_env(
        {"OMNIGENT_FEATURES": features}, setting=pool_module.host_setting()
    )

    assert (pool and pool._size) == size


def test_pool_is_never_built_off_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("omnigent._platform.IS_WINDOWS", False)
    assert pool_module.pool_from_env({"OMNIGENT_FEATURES": "runner_pool"}, setting=2) is None


def test_take_hands_the_session_to_a_pooled_worker(make_pool: Any, tmp_path: Path) -> None:
    pool = make_pool(1, worker_command=_ECHO_WORKER)
    pool.start()
    _wait_until(lambda: pool.idle_count == 1)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    log_path = tmp_path / "runner.log"

    # SECRET is only in the worker's own environment, so it must not survive.
    worker = pool.take(
        {"POOL_MARK": "from-handoff", "SYSTEMROOT": os.environ.get("SYSTEMROOT", "")},
        workspace,
        log_path,
    )

    assert worker is not None
    assert worker.wait(timeout=60) == 0
    marker, mark, cwd, leaked = log_path.read_text(encoding="utf-8").split()
    assert (marker, mark, leaked) == ("marker", "from-handoff", "False")
    assert Path(cwd).resolve() == workspace.resolve()


def test_take_without_an_idle_worker_returns_none(make_pool: Any, tmp_path: Path) -> None:
    pool = make_pool(1)
    assert pool.take({}, tmp_path, tmp_path / "log") is None


def test_pool_refills_after_every_worker_timed_out(make_pool: Any, tmp_path: Path) -> None:
    pool = make_pool(1)
    assert pool.take({}, tmp_path, tmp_path / "log") is None
    _wait_until(lambda: pool.idle_count == 1)


def test_pool_refills_after_a_handoff(make_pool: Any, tmp_path: Path) -> None:
    pool = make_pool(1)
    pool.start()
    _wait_until(lambda: pool.idle_count == 1)
    first = _idle_pids(pool)

    claimed = pool.take({}, tmp_path, tmp_path / "log")

    assert claimed is not None and claimed.pid == first[0]
    _wait_until(lambda: pool.idle_count == 1 and _idle_pids(pool) != first)


def test_pool_never_exceeds_its_size(make_pool: Any) -> None:
    pool = make_pool(2)
    pool.start()
    _wait_until(lambda: pool.idle_count == 2)
    pool._refill()
    assert pool.idle_count == 2
    assert make_pool(99)._size == pool_module.MAX_POOL_SIZE


def test_refill_starts_workers_without_holding_the_pool_lock(
    make_pool: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A slow worker start must not block a session claiming an idle worker."""
    pool = make_pool(1)
    lock_free_during_start: list[bool] = []
    real_popen = pool_module.subprocess.Popen

    def popen(*args: Any, **kwargs: Any) -> Any:
        free = pool._lock.acquire(blocking=False)
        if free:
            pool._lock.release()
        lock_free_during_start.append(free)
        return real_popen(*args, **kwargs)

    monkeypatch.setattr(pool_module.subprocess, "Popen", popen)
    pool._refill()

    assert lock_free_during_start == [True]
    assert pool.idle_count == 1


def test_expired_worker_is_discarded_not_handed_a_session(make_pool: Any, tmp_path: Path) -> None:
    pool = make_pool(1, idle_s=1.0)
    pool.start()
    _wait_until(lambda: pool.idle_count == 1)
    worker = pool._idle[0][0]

    started = pool._idle[0][1]
    _wait_until(lambda: time.monotonic() - started >= 1.0)

    assert pool.take({}, tmp_path, tmp_path / "log") is None
    assert worker.poll() is not None
    assert pool._failures == 0


def test_worker_that_exits_early_is_not_handed_a_session(make_pool: Any, tmp_path: Path) -> None:
    pool = make_pool(1, worker_command=[sys.executable, "-c", "pass"])
    pool.start()
    _wait_until(lambda: pool._idle and pool._idle[0][0].poll() is not None)

    assert pool.take({}, tmp_path, tmp_path / "log") is None
    assert pool._failures == 1


def test_pool_stops_refilling_when_workers_keep_dying(make_pool: Any) -> None:
    pool = make_pool(1, worker_command=[sys.executable, "-c", "pass"])
    for _ in range(pool_module._MAX_CONSECUTIVE_FAILURES + 1):
        pool._refill()
        for worker, _started in list(pool._idle):
            worker.wait(timeout=30)

    assert pool._size == 0
    assert pool.idle_count == 0


def test_close_stops_every_worker_and_refills(make_pool: Any, tmp_path: Path) -> None:
    pool = make_pool(2, refill_delay_s=30.0)
    pool.start()
    _wait_until(lambda: pool.idle_count == 2)
    workers = [worker for worker, _ in pool._idle]
    assert pool.take({}, tmp_path, tmp_path / "log") is not None
    claimed = workers[0]

    pool.close()

    assert all(worker.poll() is not None for worker in workers[1:])
    assert pool._refill_timer is None
    pool.start()
    assert pool._refill_timer is None
    assert pool.idle_count == 0
    claimed.wait(timeout=30)


def _fake_connect_module(tmp_path: Path) -> SimpleNamespace:
    def open_process_log_file(kind: str, prefix: str) -> tuple[Path, Any]:
        path = tmp_path / f"{prefix}.log"
        return path, path.open("ab")

    return SimpleNamespace(
        open_process_log_file=open_process_log_file,
        PROCESS_LOG_FILE_ENV_VAR="LOG_FILE",
        RUNNER_CONNECT_MARKER_ENV_VAR="CONNECT_MARKER",
        _connect_marker_path=lambda path: path.with_suffix(".connected"),
    )


class _StubPool:
    def __init__(self, worker: Any) -> None:
        self.worker = worker
        self.taken: list[tuple[dict[str, str], Path, Path]] = []
        self.started = False
        self.closed = False

    def take(self, env: dict[str, str], cwd: Path, log_path: Path) -> Any:
        self.taken.append((dict(env), cwd, log_path))
        return self.worker

    def start(self) -> None:
        self.started = True

    def close(self) -> None:
        self.closed = True


def test_spawn_wrapper_claims_a_pooled_worker(tmp_path: Path) -> None:
    calls: list[str] = []
    wrapped = pool_module.wrap_spawn_runner_proc(
        lambda *args: calls.append("original"), _fake_connect_module(tmp_path)
    )
    worker = SimpleNamespace(pid=1)
    host = SimpleNamespace(**{pool_module.POOL_ATTR: _StubPool(worker)})
    env: dict[str, str] = {}

    proc, log_path = wrapped(host, env, "sess-", tmp_path)

    assert proc is worker and calls == []
    assert env["LOG_FILE"] == str(log_path)
    assert env["CONNECT_MARKER"].endswith(".connected")
    assert getattr(host, pool_module.POOL_ATTR).taken == [(env, tmp_path, log_path)]


def test_spawn_wrapper_falls_back_when_the_pool_has_no_worker(tmp_path: Path) -> None:
    wrapped = pool_module.wrap_spawn_runner_proc(
        lambda *args: "cold", _fake_connect_module(tmp_path)
    )
    host = SimpleNamespace(**{pool_module.POOL_ATTR: _StubPool(None)})

    assert wrapped(host, {}, "sess-", tmp_path) == "cold"
    assert list(tmp_path.glob("*.log")) == []


def test_spawn_wrapper_is_inert_without_a_pool(tmp_path: Path) -> None:
    wrapped = pool_module.wrap_spawn_runner_proc(
        lambda *args: "cold", _fake_connect_module(tmp_path)
    )
    assert wrapped(SimpleNamespace(), {}, "sess-", tmp_path) == "cold"


class _Host:
    def __init__(self, fault: Exception | None = None) -> None:
        self.fault = fault
        self.pools_seen: list[Any] = []

    async def run(self) -> None:
        self.pools_seen.append(getattr(self, pool_module.POOL_ATTR, "absent"))
        if self.fault is not None:
            raise self.fault


@pytest.fixture
def host_loop_only(monkeypatch: pytest.MonkeyPatch) -> None:
    """Run the host's own loop, without the Windows shutdown listener."""
    monkeypatch.setattr(windows_daemon, "IS_WINDOWS", False)


def test_the_host_runner_keeps_the_pool_for_the_life_of_the_host(
    host_loop_only: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    pool = _StubPool(None)
    monkeypatch.setattr(pool_module, "pool_from_env", lambda **_: pool)
    host = _Host()

    asyncio.run(windows_daemon.run_host(host))

    assert host.pools_seen == [pool]
    assert pool.started and pool.closed
    assert getattr(host, pool_module.POOL_ATTR) is None


def test_the_host_runner_closes_the_pool_when_the_host_fails(
    host_loop_only: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    pool = _StubPool(None)
    monkeypatch.setattr(pool_module, "pool_from_env", lambda **_: pool)

    with pytest.raises(RuntimeError):
        asyncio.run(windows_daemon.run_host(_Host(RuntimeError("host crashed"))))
    assert pool.closed


def test_the_host_runner_adds_nothing_when_the_pool_is_off(
    host_loop_only: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pool_module, "pool_from_env", lambda **_: None)
    host = _Host()

    asyncio.run(windows_daemon.run_host(host))

    assert host.pools_seen == ["absent"]
