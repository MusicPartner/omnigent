"""Pool of pre-started idle runner processes for Windows hosts.

A new session's runner otherwise starts a fresh interpreter and imports the
runner graph before it can connect. The host keeps up to ``size`` idle
:mod:`omnigent.runner.windows_pool_worker` processes that already did that work
and hands a session to one of them. Turn on the ``runner_pool`` feature
(``OMNIGENT_FEATURES=runner_pool``) on the host. With the feature on, the host's own
``config.yaml`` can turn the pool off or say how many::

    host:
      runner_pool: false   # or the number of idle runners, at most 4

Both are read when the host starts. ``OMNIGENT_RUNNER_POOL_SIZE`` (default 1) and
``OMNIGENT_RUNNER_POOL_IDLE_S`` (default 600) tune it.
Unclaimed workers exit by themselves after the idle timeout and when the host dies.
"""

from __future__ import annotations

import contextlib
import functools
import json
import logging
import os
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any

import yaml

from omnigent.server.feature_flags import Feature, resolve_feature_flags

_logger = logging.getLogger(__name__)

POOL_SIZE_ENV_VAR = "OMNIGENT_RUNNER_POOL_SIZE"
POOL_IDLE_ENV_VAR = "OMNIGENT_RUNNER_POOL_IDLE_S"

DEFAULT_POOL_SIZE = 1
MAX_POOL_SIZE = 4
DEFAULT_IDLE_S = 600.0
# The replacement worker starts after the claimed runner's own start-up burst.
DEFAULT_REFILL_DELAY_S = 3.0
# A worker that dies this many times in a row without being claimed stops the pool.
_MAX_CONSECUTIVE_FAILURES = 3
# A worker this close to its idle exit may die before the handoff lands.
_IDLE_MARGIN_S = 5.0


def _worker_command(idle_s: float) -> list[str]:
    # -P keeps the cwd off sys.path, as for a directly launched runner.
    return [
        sys.executable,
        "-P",
        "-m",
        "omnigent.runner.windows_pool_worker",
        "--idle-s",
        str(idle_s),
    ]


class RunnerPool:
    """Idle runner processes waiting for a session.

    :param size: Number of idle workers to keep ready.
    :param idle_s: Seconds an unclaimed worker lives.
    :param refill_delay_s: Delay before a claimed worker is replaced.
    :param worker_command: Worker argv factory; replaced by tests.
    """

    def __init__(
        self,
        size: int = DEFAULT_POOL_SIZE,
        *,
        idle_s: float = DEFAULT_IDLE_S,
        refill_delay_s: float = DEFAULT_REFILL_DELAY_S,
        worker_command: Sequence[str] | None = None,
    ) -> None:
        self._size = max(0, min(size, MAX_POOL_SIZE))
        self._idle_s = idle_s
        self._refill_delay_s = refill_delay_s
        self._worker_command = list(worker_command or _worker_command(idle_s))
        self._lock = threading.Lock()
        self._idle: list[tuple[subprocess.Popen[str], float]] = []
        self._closed = False
        self._failures = 0
        self._refill_timer: threading.Timer | None = None
        self._refill_serial = threading.Lock()

    @property
    def idle_count(self) -> int:
        """Number of live idle workers."""
        with self._lock:
            stale = self._prune_locked()
            count = len(self._idle)
        self._discard_stale(stale)
        return count

    def start(self) -> None:
        """Fill the pool in the background."""
        self._schedule_refill(0.0)

    def take(
        self,
        env: Mapping[str, str],
        cwd: Path,
        log_path: Path,
    ) -> subprocess.Popen[str] | None:
        """Hand a session to an idle worker.

        :param env: Complete runner environment.
        :param cwd: Session workspace, the runner's working directory.
        :param log_path: Runner log file the worker redirects its stdio to.
        :returns: The worker, now running the runner, or ``None`` when no worker
            accepted the handoff (the caller starts a runner the usual way).
        """
        line = json.dumps({"env": dict(env), "cwd": str(cwd), "log_path": str(log_path)}) + "\n"
        while True:
            worker = self._pop_idle()
            if worker is None:
                # Idle workers may all have timed out; fill the pool for the next session.
                self._schedule_refill(self._refill_delay_s)
                return None
            try:
                assert worker.stdin is not None
                worker.stdin.write(line)
                worker.stdin.close()
            except (OSError, ValueError):
                _stop_worker(worker)
                continue
            with self._lock:
                self._failures = 0
            self._schedule_refill(self._refill_delay_s)
            return worker

    def close(self) -> None:
        """Stop every idle worker and further refills."""
        with self._lock:
            self._closed = True
            workers = [worker for worker, _ in self._idle]
            self._idle.clear()
            timer, self._refill_timer = self._refill_timer, None
        if timer is not None:
            timer.cancel()
        for worker in workers:
            _stop_worker(worker)

    def _pop_idle(self) -> subprocess.Popen[str] | None:
        with self._lock:
            stale = self._prune_locked()
            worker = self._idle.pop(0)[0] if self._idle else None
        self._discard_stale(stale)
        return worker

    def _prune_locked(self) -> list[tuple[subprocess.Popen[str], bool]]:
        """Drop workers that exited or are about to time out; return them, flagging failures."""
        now = time.monotonic()
        margin = min(_IDLE_MARGIN_S, self._idle_s * 0.1)
        live: list[tuple[subprocess.Popen[str], float]] = []
        stale: list[tuple[subprocess.Popen[str], bool]] = []
        for worker, started in self._idle:
            expiring = now - started >= self._idle_s - margin
            if worker.poll() is None and not expiring:
                live.append((worker, started))
            else:
                # Dying before its idle timeout means the worker itself is broken.
                stale.append((worker, not expiring))
        self._idle = live
        return stale

    def _discard_stale(self, stale: list[tuple[subprocess.Popen[str], bool]]) -> None:
        """Stop pruned workers outside the lock and count the broken ones."""
        for worker, _ in stale:
            _stop_worker(worker)
        failures = sum(1 for _, failed in stale if failed)
        if failures:
            with self._lock:
                self._failures += failures

    def _schedule_refill(self, delay_s: float) -> None:
        with self._lock:
            if self._closed or self._size == 0 or self._refill_timer is not None:
                return
            timer = threading.Timer(delay_s, self._refill)
            timer.daemon = True
            self._refill_timer = timer
        timer.start()

    def _refill(self) -> None:
        # One refill at a time; process starts and waits run outside the pool lock.
        with self._refill_serial:
            with self._lock:
                self._refill_timer = None
                if self._closed:
                    return
                stale = self._prune_locked()
            self._discard_stale(stale)
            with self._lock:
                if self._failures >= _MAX_CONSECUTIVE_FAILURES:
                    _logger.warning("Runner pool workers keep exiting early; pool disabled")
                    self._size = 0
                    return
                missing = self._size - len(self._idle)
            started: list[tuple[subprocess.Popen[str], float]] = []
            for _ in range(max(0, missing)):
                try:
                    worker = subprocess.Popen(
                        self._worker_command,
                        stdin=subprocess.PIPE,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        text=True,
                        encoding="utf-8",
                        # A cwd inside a workspace would lock that directory.
                        cwd=tempfile.gettempdir(),
                        creationflags=_creation_flags(),
                    )
                except OSError:
                    _logger.warning("Cannot start a pooled runner worker", exc_info=True)
                    with self._lock:
                        self._failures += 1
                    break
                started.append((worker, time.monotonic()))
            with self._lock:
                if not self._closed:
                    self._idle.extend(started)
                    started = []
            for worker, _ in started:
                _stop_worker(worker)


def _stop_worker(worker: subprocess.Popen[str]) -> None:
    """Kill a worker that is no longer in the pool and reap it."""
    if worker.poll() is None:
        worker.kill()
    with contextlib.suppress(OSError, ValueError):
        if worker.stdin is not None:
            worker.stdin.close()
    with contextlib.suppress(subprocess.TimeoutExpired):
        worker.wait(timeout=5.0)


def _creation_flags() -> int:
    from omnigent.inner import _proc

    # Own process group and hidden console, as for a directly spawned runner.
    return _proc.spawn_kwargs().get("creationflags", 0) | getattr(
        subprocess, "CREATE_NO_WINDOW", 0
    )


POOL_ATTR = "_windows_runner_pool"


def wrap_spawn_runner_proc(original: Callable[..., Any], module: Any) -> Callable[..., Any]:
    """Wrap ``HostProcess._spawn_runner_proc`` to claim a pooled worker first.

    :param original: The upstream method.
    :param module: ``omnigent.host.connect``, for its log and marker helpers.
    :returns: A method that falls back to *original* when no worker is available.
    """

    @functools.wraps(original)
    def spawn(self: Any, env: dict[str, str], session_slug: str, workspace: Path) -> Any:
        pool: RunnerPool | None = getattr(self, POOL_ATTR, None)
        if pool is None:
            return original(self, env, session_slug, workspace)
        log_path, log_fh = module.open_process_log_file("runner", prefix=f"runner-{session_slug}")
        try:
            env[module.PROCESS_LOG_FILE_ENV_VAR] = str(log_path)
            env[module.RUNNER_CONNECT_MARKER_ENV_VAR] = str(module._connect_marker_path(log_path))
            worker = pool.take(env, workspace, log_path)
        finally:
            log_fh.close()
        if worker is not None:
            _logger.info("Runner started from the pool (pid=%s)", worker.pid)
            return worker, log_path
        with contextlib.suppress(OSError):
            log_path.unlink()
        return original(self, env, session_slug, workspace)

    return spawn


@contextlib.contextmanager
def attached(host: Any) -> Iterator[None]:
    """Keep the pool on *host* exactly as long as the block (the host loop) runs.

    :param host: The ``HostProcess`` whose runner spawns claim pooled workers.
    """
    pool = pool_from_env(setting=host_setting())
    if pool is None:
        yield
        return
    setattr(host, POOL_ATTR, pool)
    pool.start()
    try:
        yield
    finally:
        setattr(host, POOL_ATTR, None)
        pool.close()


def host_setting() -> int | None:
    """Return ``host.runner_pool`` of this machine's config, or ``None`` when it says nothing.

    ``bool`` is an ``int``: ``True`` asks for the default size.
    """
    from omnigent.config import load_global_config

    try:
        section = load_global_config().get("host")
        value = section.get("runner_pool") if isinstance(section, dict) else None
    except (OSError, ValueError, AttributeError, yaml.YAMLError):
        _logger.warning("Could not read host.runner_pool from the config")
        return None
    if value is None or isinstance(value, int):
        return value
    _logger.warning("Ignoring host.runner_pool: it is not true, false or a number")
    return None


def pool_from_env(
    env: Mapping[str, str] | None = None, *, setting: int | None = None
) -> RunnerPool | None:
    """Build the pool the environment asks for, unless this host turned it off.

    :param env: Environment to read; defaults to ``os.environ``.
    :param setting: The host's own setting (:func:`host_setting`): off, or how many.
    :returns: A pool on Windows when the ``runner_pool`` feature is on, else ``None``.
    """
    from omnigent._platform import IS_WINDOWS

    values = os.environ if env is None else env
    if not IS_WINDOWS or not resolve_feature_flags(values).enabled(Feature.RUNNER_POOL):
        return None
    if setting is None:
        setting = True
    if setting <= 0:
        return None

    def number(name: str, default: float) -> float:
        try:
            return float(values.get(name, default))
        except ValueError:
            return default

    return RunnerPool(
        int(number(POOL_SIZE_ENV_VAR, DEFAULT_POOL_SIZE)) if setting is True else setting,
        idle_s=number(POOL_IDLE_ENV_VAR, DEFAULT_IDLE_S),
    )
