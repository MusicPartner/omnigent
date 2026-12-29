"""What a runner asks a server about connections, and a session read without an envelope."""

from __future__ import annotations

import dataclasses
from typing import Any

import httpx
import pytest

from omnigent._fork.project_connection_native import ClaudeLaunchPlan
from omnigent._fork.project_connection_runner import (
    server_may_have_connections,
    wrap_fetch_native_launch_snapshot,
    wrap_load_legacy_claude_launch_metadata,
)
from omnigent.runner.native import orchestration
from omnigent.util import http_retry

ROUTED = {
    "omnigent.project_connection": "codex+isolated",
    "omnigent.managed_connection": "c" * 32,
    "team": "a",
}
ARGS = ["--search"]


def _client(info: Any, status: int = 200) -> httpx.AsyncClient:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/info"
        if isinstance(info, Exception):
            raise info
        return httpx.Response(status, json=info)

    return httpx.AsyncClient(
        base_url="https://x.example.com", transport=httpx.MockTransport(handler)
    )


@pytest.mark.parametrize(
    ("info", "status", "possible"),
    [
        # Only a server of an earlier build says no.
        ({"features": {"project_connections": False}}, 200, False),
        ({"features": {}}, 200, False),
        ({"features": {"project_connections": True}}, 200, True),
        ({"features": {"project_connections": False}}, 503, True),
        (httpx.ConnectError("down"), 200, True),
    ],
)
async def test_connections_are_ruled_out_only_by_an_answer(
    info: Any, status: int, possible: bool
) -> None:
    async with _client(info, status) as client:
        assert await server_may_have_connections(client) is possible
    assert await server_may_have_connections(None) is True


async def test_a_rate_limited_info_probe_is_sent_again(monkeypatch: pytest.MonkeyPatch) -> None:
    pauses: list[float] = []

    async def pause(seconds: float) -> None:
        pauses.append(seconds)

    monkeypatch.setattr(http_retry, "_sleep", pause)
    statuses = iter([429, 200])

    def handler(request: httpx.Request) -> httpx.Response:
        status = next(statuses)
        body = {"features": {"project_connections": False}} if status == 200 else {}
        return httpx.Response(status, json=body)

    async with httpx.AsyncClient(
        base_url="https://x.example.com", transport=httpx.MockTransport(handler)
    ) as client:
        assert await server_may_have_connections(client) is False
    assert len(pauses) == 1


async def _snapshot(**_: Any) -> dict[str, Any]:
    return {"labels": dict(ROUTED), "terminal_launch_args": list(ARGS), "model_override": "m"}


async def test_a_routed_snapshot_is_used_as_it_was_read() -> None:
    fetch = wrap_fetch_native_launch_snapshot(_snapshot, None)
    async with _client(AssertionError("no /v1/info call")) as client:
        snapshot = await fetch(server_client=client, session_id="s", runtime_label="Codex")
    assert snapshot == await _snapshot()


async def test_an_unrouted_snapshot_never_asks_the_server() -> None:
    async def plain(**_: Any) -> dict[str, Any]:
        return {"labels": {"team": "a"}}

    fetch = wrap_fetch_native_launch_snapshot(plain, None)
    async with _client(AssertionError("no /v1/info call")) as client:
        assert (await fetch(server_client=client))["labels"] == {"team": "a"}


@dataclasses.dataclass(frozen=True)
class _Metadata:
    terminal_launch_args: list[str] | None
    plan: ClaudeLaunchPlan


async def test_claude_metadata_without_an_envelope_is_used_as_it_was_read() -> None:
    labels = {**ROUTED, "omnigent.project_connection": "claude"}
    read = _Metadata(["--verbose"], ClaudeLaunchPlan("s", labels))

    async def legacy(server_client: Any, session_id: str) -> _Metadata:
        return read

    load = wrap_load_legacy_claude_launch_metadata(legacy, None)
    async with _client(AssertionError("no /v1/info call")) as client:
        assert await load(client, "s") is read


async def test_the_runners_own_snapshot_read_plans_the_launch_from_its_labels() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/sessions/s"
        return httpx.Response(200, json={"labels": ROUTED})

    async with httpx.AsyncClient(
        base_url="https://x.example.com", transport=httpx.MockTransport(handler)
    ) as client:
        metadata = await orchestration._load_legacy_claude_launch_metadata(client, "s")
    assert metadata.plan.routing == {key: ROUTED[key] for key in ROUTED if key != "team"}


def test_the_runner_snapshot_paths_are_patched() -> None:
    for name in ("_fetch_native_launch_snapshot", "_load_legacy_claude_launch_metadata"):
        assert hasattr(getattr(orchestration, name), "__wrapped__"), name
