"""A runner reading the session snapshot drops routing only when the server says it is off."""

from __future__ import annotations

import dataclasses
from typing import Any

import httpx
import pytest

from omnigent._fork.project_connection_native import ClaudeLaunchPlan
from omnigent._fork.project_connection_runner import (
    server_says_connections_off,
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
ARGS = ["--profile", "omnigent_project", "--search"]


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
    ("info", "status", "off"),
    [
        ({"features": {"project_connections": False}}, 200, True),
        ({"features": {"project_connections": True}}, 200, False),
        ({"features": {}}, 200, False),
        ({}, 200, False),
        ({"features": {"project_connections": False}}, 503, False),
        (httpx.ConnectError("down"), 200, False),
    ],
)
async def test_only_an_explicit_off_counts(info: Any, status: int, off: bool) -> None:
    async with _client(info, status) as client:
        assert await server_says_connections_off(client) is off
    assert await server_says_connections_off(None) is False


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
        assert await server_says_connections_off(client) is True
    assert len(pauses) == 1


async def _snapshot(**_: Any) -> dict[str, Any]:
    return {"labels": dict(ROUTED), "terminal_launch_args": list(ARGS), "model_override": "m"}


async def test_a_snapshot_drops_routing_when_the_server_says_off() -> None:
    fetch = wrap_fetch_native_launch_snapshot(_snapshot, None)
    async with _client({"features": {"project_connections": False}}) as client:
        snapshot = await fetch(server_client=client, session_id="s", runtime_label="Codex")
    assert snapshot["labels"] == {"team": "a"}
    assert snapshot["terminal_launch_args"] == ["--search"]
    assert snapshot["model_override"] == "m"


@pytest.mark.parametrize(
    "info", [{"features": {"project_connections": True}}, httpx.ConnectError("down")]
)
async def test_a_snapshot_keeps_routing_unless_the_server_says_off(info: Any) -> None:
    fetch = wrap_fetch_native_launch_snapshot(_snapshot, None)
    async with _client(info) as client:
        snapshot = await fetch(server_client=client, session_id="s", runtime_label="Codex")
    assert snapshot["labels"] == ROUTED and snapshot["terminal_launch_args"] == ARGS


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


@pytest.mark.parametrize(("off", "routed"), [(True, False), (False, True)])
async def test_claude_metadata_without_an_envelope_follows_the_server(
    off: bool, routed: bool
) -> None:
    async def legacy(server_client: Any, session_id: str) -> _Metadata:
        labels = {**ROUTED, "omnigent.project_connection": "claude"}
        return _Metadata(
            ["--settings", "/p/settings.json", "--verbose"], ClaudeLaunchPlan(session_id, labels)
        )

    load = wrap_load_legacy_claude_launch_metadata(legacy, None)
    async with _client({"features": {"project_connections": not off}}) as client:
        metadata = await load(client, "s")
    if routed:
        assert metadata.plan.routing["omnigent.project_connection"] == "claude"
        assert metadata.plan.managed
        assert metadata.terminal_launch_args == ["--settings", "/p/settings.json", "--verbose"]
    else:
        assert metadata.plan.routing == {} and not metadata.plan.managed
        assert metadata.terminal_launch_args == ["--verbose"]


@pytest.mark.parametrize(("off", "routed"), [(True, False), (False, True)])
async def test_the_runners_own_snapshot_read_plans_the_launch_from_its_labels(
    off: bool, routed: bool
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/info":
            return httpx.Response(200, json={"features": {"project_connections": not off}})
        assert request.url.path == "/v1/sessions/s"
        return httpx.Response(200, json={"labels": ROUTED})

    async with httpx.AsyncClient(
        base_url="https://x.example.com", transport=httpx.MockTransport(handler)
    ) as client:
        metadata = await orchestration._load_legacy_claude_launch_metadata(client, "s")
    expected = {key: value for key, value in ROUTED.items() if key != "team"} if routed else {}
    assert metadata.plan.routing == expected


def test_the_runner_snapshot_paths_are_patched() -> None:
    for name in ("_fetch_native_launch_snapshot", "_load_legacy_claude_launch_metadata"):
        assert hasattr(getattr(orchestration, name), "__wrapped__"), name
