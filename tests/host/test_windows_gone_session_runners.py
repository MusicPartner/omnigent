"""The host stops runners whose session the server no longer has."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest

from omnigent.host import windows_gone_session_runners as sweep
from omnigent.host.connect import _RunnerHandle
from omnigent.host.identity import HOST_TOKEN_ENV_VAR

_SERVER = "https://omnigent.example.com"


class _Host:
    """The ``HostProcess`` surface the sweep uses."""

    def __init__(self, runners: dict[str, _RunnerHandle]) -> None:
        self._runners = runners
        self._runner_lifecycle_lock = asyncio.Lock()
        self._runner_stop_tasks: set[asyncio.Task[None]] = set()
        self._server_url = _SERVER
        self.stopped: list[tuple[object, str]] = []

    def _build_connect_headers(self) -> dict[str, str]:
        return {"Authorization": "Bearer host-token"}

    async def _stop_runner_and_trigger(self, proc: object, reason: str) -> None:
        self.stopped.append((proc, reason))


def _handle(session_id: str, tmp_path: Path) -> _RunnerHandle:
    return _RunnerHandle(proc=object(), log_path=tmp_path / "runner.log", session_id=session_id)  # type: ignore[arg-type]


def _runner_status(status: int, **body: Any) -> Callable[[httpx.Request], httpx.Response]:
    """A healthy server without the session, answering the runner status as given."""

    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/health":
            return httpx.Response(200)
        if request.url.path == "/v1/sessions/conv_gone":
            return httpx.Response(404)
        assert re.fullmatch(r"/v1/runners/runner_\w+/status", request.url.path)
        return httpx.Response(status, **body)

    return answer


def _serve(
    monkeypatch: pytest.MonkeyPatch, answer: Callable[[httpx.Request], httpx.Response]
) -> None:
    real_client = httpx.Client

    def client(**kwargs: Any) -> httpx.Client:
        kwargs.pop("verify")
        return real_client(transport=httpx.MockTransport(answer), **kwargs)

    monkeypatch.setattr(sweep.httpx, "Client", client)


async def test_runner_stops_after_two_sweeps_find_its_session_gone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _serve(monkeypatch, _runner_status(200, json={"online": False}))
    gone, live = _handle("conv_gone", tmp_path), _handle("conv_live", tmp_path)
    host: Any = _Host({"runner_gone": gone, "runner_live": live})
    probed: list[list[str]] = []

    def probe(server_url: str, headers: dict[str, str], session_ids: list[str]) -> set[str]:
        assert (server_url, headers) == (_SERVER, {"Authorization": "Bearer host-token"})
        probed.append(session_ids)
        return {"conv_gone"}

    suspects = await sweep.sweep_once(host, frozenset(), probe=probe)
    assert suspects == {"runner_gone"}
    assert set(host._runners) == {"runner_gone", "runner_live"}

    suspects = await sweep.sweep_once(host, suspects, probe=probe)
    await asyncio.gather(*list(host._runner_stop_tasks))
    assert suspects == frozenset()
    assert set(host._runners) == {"runner_live"}
    assert gone.stop_requested
    assert host.stopped == [(gone.proc, "runner_stopped")]
    assert probed == [["conv_gone", "conv_live"], ["conv_gone", "conv_live"]]


async def test_runner_that_still_serves_another_session_is_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # After Claude `/clear` the new session uses the runner launched for the deleted one.
    _serve(monkeypatch, _runner_status(200, json={"online": True}))
    handle = _handle("conv_gone", tmp_path)
    host: Any = _Host({"runner_shared": handle})

    suspects = await sweep.sweep_once(host, frozenset())
    suspects = await sweep.sweep_once(host, suspects)
    await asyncio.gather(*list(host._runner_stop_tasks))

    assert suspects == frozenset()
    assert host._runners == {"runner_shared": handle}
    assert host.stopped == []


@pytest.mark.parametrize(
    ("answer", "offline"),
    [
        (_runner_status(200, json={"online": False}), {"runner_a"}),
        (_runner_status(404, json={"detail": "Not Found"}), set()),
        (_runner_status(429), set()),
        (_runner_status(200, text="<html>sign in</html>"), set()),
    ],
)
def test_only_a_clear_offline_answer_counts_as_offline(
    monkeypatch: pytest.MonkeyPatch,
    answer: Callable[[httpx.Request], httpx.Response],
    offline: set[str],
) -> None:
    _serve(monkeypatch, answer)
    assert sweep.probe_offline_runners(_SERVER, {}, ["runner_a"]) == offline


async def test_sweeps_start_at_once_and_survive_a_failed_sweep(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[frozenset[str]] = []
    done = asyncio.Event()

    async def sweep_once(_host: object, suspects: frozenset[str]) -> frozenset[str]:
        seen.append(suspects)
        if len(seen) == 1:
            raise RuntimeError("probe failed")
        if len(seen) == 2:
            return frozenset({"runner_a"})
        done.set()
        return frozenset()

    monkeypatch.setattr(sweep, "sweep_once", sweep_once)
    # A failed sweep clears the suspects; the next one starts from nothing.
    task = asyncio.create_task(sweep.run_sweeps(object(), interval_s=0))  # type: ignore[arg-type]
    await asyncio.wait_for(done.wait(), timeout=2)
    task.cancel()
    assert seen[:3] == [frozenset(), frozenset(), frozenset({"runner_a"})]


async def test_unhealthy_server_never_stops_a_runner(tmp_path: Path) -> None:
    handle = _handle("conv_a", tmp_path)
    host: Any = _Host({"runner_a": handle})
    suspects = await sweep.sweep_once(host, frozenset({"runner_a"}), probe=lambda *_: None)
    assert suspects == frozenset()
    assert host._runners == {"runner_a": handle}
    assert host.stopped == []


def test_probe_reports_missing_sessions_only_from_a_healthy_server(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requests: list[httpx.Request] = []
    health = {"status": 200}

    def answer(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path == "/health":
            return httpx.Response(health["status"])
        return httpx.Response(404 if request.url.path.endswith("/conv_gone") else 200)

    _serve(monkeypatch, answer)
    headers = {"Authorization": "Bearer host-token"}
    assert sweep.probe_gone_sessions(_SERVER, headers, ["conv_gone", "conv_live"]) == {"conv_gone"}
    assert requests[1].url.path == "/v1/sessions/conv_gone"
    assert requests[1].url.params["include_items"] == "false"
    assert requests[1].headers["Authorization"] == "Bearer host-token"

    health["status"] = 502
    assert sweep.probe_gone_sessions(_SERVER, headers, ["conv_gone"]) is None


def test_a_rate_limited_server_skips_the_sweep_without_waiting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/health":
            return httpx.Response(200)
        asked.append(request.url.path)
        return httpx.Response(429, headers={"retry-after": "60"})

    _serve(monkeypatch, answer)
    headers = {"Authorization": "Bearer host-token"}
    # No session reads as gone, and the sweep stops at the first 429.
    assert sweep.probe_gone_sessions(_SERVER, headers, ["conv_a", "conv_b", "conv_c"]) is None
    assert asked == ["/v1/sessions/conv_a"]


async def test_sweep_runs_beside_the_recovery_loop_until_the_connection_ends(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sweeping = asyncio.Event()

    async def run_sweeps(_host: object) -> None:
        sweeping.set()
        await asyncio.Event().wait()

    async def recovery_disabled(_self: object, _ws: object) -> None:
        return None

    async def run_stale_temp_sweeps() -> None:
        await asyncio.Event().wait()

    monkeypatch.delenv(HOST_TOKEN_ENV_VAR, raising=False)
    monkeypatch.setattr(sweep, "run_sweeps", run_sweeps)
    monkeypatch.setattr(
        "omnigent.host.windows_stale_temp_dirs.run_stale_temp_sweeps", run_stale_temp_sweeps
    )
    loop = sweep.wrap_session_recovery_loop(recovery_disabled, is_windows=lambda: True)
    task = asyncio.create_task(loop(object(), object()))
    await asyncio.wait_for(sweeping.wait(), timeout=2)
    assert not task.done()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


async def test_managed_host_does_not_sweep(monkeypatch: pytest.MonkeyPatch) -> None:
    async def run_sweeps(_host: object) -> None:
        raise AssertionError("a managed host must not sweep")

    async def recovery_disabled(_self: object, _ws: object) -> None:
        return None

    monkeypatch.setenv(HOST_TOKEN_ENV_VAR, "managed-token")
    monkeypatch.setattr(sweep, "run_sweeps", run_sweeps)
    loop = sweep.wrap_session_recovery_loop(recovery_disabled, is_windows=lambda: True)
    await asyncio.wait_for(loop(object(), object()), timeout=2)
