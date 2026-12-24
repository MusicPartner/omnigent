"""Stop runners whose session the server no longer has.

A runner drains itself when the server delivers its primary session's delete, but a
runner that delete never reaches (its binding moved, or the server saw it offline) idles
for the full idle timeout and keeps its memory, its psmux servers and, on Windows, its
folder. The host therefore asks the server about each tracked runner's session every few
minutes and stops a runner whose session answered 404 on two consecutive sweeps while the
server's health check passed and the runner itself was offline there. A runner that is
online may serve another session (Claude ``/clear``, a fork or a side chat share the
runner), so it is left to its idle timeout.
"""

from __future__ import annotations

import asyncio
import functools
import logging
import os
from collections.abc import Callable, Coroutine, Iterable, Mapping
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

import httpx

if TYPE_CHECKING:
    from omnigent.host.connect import HostProcess

_logger = logging.getLogger(__name__)

SWEEP_INTERVAL_S = 300.0
_PROBE_TIMEOUT_S = 10.0
# The cheapest snapshot: existence and access only.
_SESSION_PROBE_PARAMS = {
    "include_items": "false",
    "include_liveness": "false",
    "include_live_status": "false",
    "include_usage": "false",
}


def probe_gone_sessions(
    server_url: str, headers: Mapping[str, str], session_ids: Iterable[str]
) -> set[str] | None:
    """Return the sessions the server answered 404 for. Blocking.

    :param server_url: Server base URL, e.g. ``"https://omnigent.example.com"``.
    :param headers: The host's authenticated request headers.
    :param session_ids: Sessions to look up, e.g. ``["conv_abc123"]``.
    :returns: The gone sessions, or ``None`` when the server is unhealthy or
        unreachable (a restarting backend behind a proxy can answer 404 for anything).
    """
    from omnigent.util.tls import client_ssl_context

    try:
        with httpx.Client(
            headers=dict(headers), timeout=_PROBE_TIMEOUT_S, verify=client_ssl_context()
        ) as client:
            if client.get(f"{server_url}/health").status_code != 200:
                return None
            gone: set[str] = set()
            for session_id in session_ids:
                response = client.get(  # custom-lint: disable=server-call-retry -- skipped on 429
                    f"{server_url}/v1/sessions/{quote(session_id, safe='')}",
                    params=_SESSION_PROBE_PARAMS,
                )
                # A rate-limited server answers nothing about the rest; the next sweep asks again.
                if response.status_code == 429:
                    return None
                if response.status_code == 404:
                    gone.add(session_id)
            return gone
    except httpx.HTTPError:
        _logger.info("Runner session sweep skipped: server unreachable", exc_info=True)
        return None


def probe_offline_runners(
    server_url: str, headers: Mapping[str, str], runner_ids: Iterable[str]
) -> set[str]:
    """Return the runners the server clearly answered are offline. Blocking.

    :param server_url: Server base URL, e.g. ``"https://omnigent.example.com"``.
    :param headers: The host's authenticated request headers.
    :param runner_ids: Runners to look up, e.g. ``["runner_abc123"]``.
    :returns: The offline runners; a failed or unreadable answer is not offline.
    """
    from omnigent.util.tls import client_ssl_context

    offline: set[str] = set()
    try:
        with httpx.Client(
            headers=dict(headers), timeout=_PROBE_TIMEOUT_S, verify=client_ssl_context()
        ) as client:
            for runner_id in runner_ids:
                response = client.get(  # custom-lint: disable=server-call-retry -- next sweep asks
                    f"{server_url}/v1/runners/{quote(runner_id, safe='')}/status"
                )
                if response.status_code == 200 and response.json().get("online") is False:
                    offline.add(runner_id)
    except (httpx.HTTPError, ValueError):
        _logger.info("Runner status lookup failed; keeping the runners", exc_info=True)
    return offline


async def sweep_once(
    host: HostProcess,
    suspects: frozenset[str],
    *,
    probe: Callable[..., set[str] | None] = probe_gone_sessions,
) -> frozenset[str]:
    """Stop offline runners whose session was gone on this and the previous sweep.

    :param host: The connected host process.
    :param suspects: Runner ids that were offline without a session on the previous sweep.
    :param probe: Blocking session probe, injectable for tests.
    :returns: Runner ids that are offline without a session now for the first time.
    """
    tracked = {
        runner_id: handle.session_id
        for runner_id, handle in host._runners.items()
        if handle.session_id and not handle.stop_requested
    }
    if not tracked:
        return frozenset()
    headers = await asyncio.to_thread(host._build_connect_headers)
    gone_sessions = await asyncio.to_thread(
        probe, host._server_url, headers, sorted(set(tracked.values()))
    )
    if gone_sessions is None:
        return frozenset()
    without_session = sorted(rid for rid, sid in tracked.items() if sid in gone_sessions)
    if not without_session:
        return frozenset()
    gone = frozenset(
        await asyncio.to_thread(probe_offline_runners, host._server_url, headers, without_session)
    )
    for runner_id in sorted(gone & suspects):
        session_id = tracked[runner_id]
        async with host._runner_lifecycle_lock:
            handle = host._runners.get(runner_id)
            if handle is None or handle.session_id != session_id or handle.stop_requested:
                continue
            del host._runners[runner_id]
            handle.stop_requested = True
        _logger.warning(
            "Stopping runner %s: its session no longer exists on the server",
            runner_id,
            extra={"session_id": session_id},
        )
        _spawn_stop(host, runner_id, handle)
    return gone - suspects


def _spawn_stop(host: HostProcess, runner_id: str, handle: Any) -> None:
    """Terminate a claimed runner as a retained task the host drains at shutdown."""

    async def stop() -> None:
        try:
            await host._stop_runner_and_trigger(handle.proc, "runner_stopped")
        except Exception:  # must never die unobserved
            _logger.warning(
                "Failed to stop runner %s whose session is gone", runner_id, exc_info=True
            )

    task = asyncio.create_task(stop(), name=f"runner-session-gone:{runner_id}")
    host._runner_stop_tasks.add(task)
    task.add_done_callback(host._runner_stop_tasks.discard)


async def run_sweeps(host: HostProcess, *, interval_s: float = SWEEP_INTERVAL_S) -> None:
    """Sweep at once, then every *interval_s*, until cancelled with the host's connection.

    The first sweep runs on connect so runners that outlived a server restart or a host
    reconnect are checked without waiting a full interval.
    """
    suspects: frozenset[str] = frozenset()
    while True:
        try:
            suspects = await sweep_once(host, suspects)
        except Exception:
            _logger.warning("Runner session sweep failed", exc_info=True)
            suspects = frozenset()
        await asyncio.sleep(interval_s)


def wrap_session_recovery_loop(
    original: Callable[..., Coroutine[Any, Any, None]], *, is_windows: Callable[[], bool]
) -> Callable[..., Coroutine[Any, Any, None]]:
    """Run the gone-session sweep beside ``HostProcess._session_recovery_loop``.

    The recovery loop runs once per tunnel connection and is cancelled on disconnect, so
    the sweeps share its lifetime. The stale temp-dir sweep
    (``windows_stale_temp_dirs``) runs beside it. Managed hosts are skipped: they
    authenticate with a host token, and a session lookup that answers 404 there does not
    prove the session is gone.
    """
    from omnigent.host.identity import HOST_TOKEN_ENV_VAR

    @functools.wraps(original)
    async def recovery_loop(self: HostProcess, ws: Any) -> None:
        if not is_windows() or os.environ.get(HOST_TOKEN_ENV_VAR):
            await original(self, ws)
            return
        from omnigent.host.windows_stale_temp_dirs import run_stale_temp_sweeps

        async with asyncio.TaskGroup() as group:
            group.create_task(original(self, ws))
            group.create_task(run_sweeps(self))
            group.create_task(run_stale_temp_sweeps())

    return recovery_loop
