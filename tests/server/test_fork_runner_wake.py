"""Waking a session's runner needs edit access, skips archived sessions and is idempotent."""

import asyncio
from typing import Any

import httpx
import pytest

from omnigent.server.auth import LEVEL_READ
from omnigent.server.routes._sessions import orchestration
from omnigent.stores.permission_store.sqlalchemy_store import SqlAlchemyPermissionStore
from tests.server.helpers import create_test_agent

pytestmark = pytest.mark.asyncio

ONLINE_RUNNER = object()


async def _create_session(client: httpx.AsyncClient, **headers: str) -> str:
    agent = await create_test_agent(client, **({"user": headers["user"]} if headers else {}))
    created = await client.post(
        "/v1/sessions",
        json={"agent_id": agent["id"]},
        headers={"X-Forwarded-Email": headers["user"]} if headers else None,
    )
    assert created.status_code == 201
    return created.json()["id"]


def _stub_ensure(monkeypatch: pytest.MonkeyPatch, runner: Any) -> list[str]:
    calls: list[str] = []

    async def fake_ensure(*, session_id: str, conv: Any, **_: Any) -> tuple[Any, Any]:
        calls.append(session_id)
        return runner, conv

    monkeypatch.setattr(orchestration, "ensure_runner_connected", fake_ensure)
    return calls


async def test_wake_launches_the_runner(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = _stub_ensure(monkeypatch, ONLINE_RUNNER)
    session_id = await _create_session(client)

    response = await client.post(f"/v1/sessions/{session_id}/runner/wake")

    assert response.status_code == 202
    assert response.json() == {"status": "online"}
    assert calls == [session_id]


async def test_wake_reports_unavailable_when_nothing_can_start(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _stub_ensure(monkeypatch, None)
    session_id = await _create_session(client)

    response = await client.post(f"/v1/sessions/{session_id}/runner/wake")

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "runner_unavailable"


async def test_wake_refuses_an_archived_session(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = _stub_ensure(monkeypatch, ONLINE_RUNNER)
    session_id = await _create_session(client)
    archived = await client.patch(f"/v1/sessions/{session_id}", json={"archived": True})
    assert archived.status_code == 200

    response = await client.post(f"/v1/sessions/{session_id}/runner/wake")

    assert response.status_code == 409
    assert calls == []


async def test_second_wake_during_a_launch_does_nothing(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    started = asyncio.Event()
    release = asyncio.Event()
    launches: list[str] = []

    async def slow_ensure(*, session_id: str, conv: Any, **_: Any) -> tuple[Any, Any]:
        launches.append(session_id)
        started.set()
        await release.wait()
        return ONLINE_RUNNER, conv

    monkeypatch.setattr(orchestration, "ensure_runner_connected", slow_ensure)
    session_id = await _create_session(client)
    url = f"/v1/sessions/{session_id}/runner/wake"

    first = asyncio.create_task(client.post(url))
    await started.wait()
    second = await client.post(url)
    release.set()
    first_response = await first

    assert second.status_code == 202
    assert second.json() == {"status": "launching"}
    assert first_response.json() == {"status": "online"}
    assert launches == [session_id]
    # A finished launch clears the guard, so the next wake runs again.
    await client.post(url)
    assert launches == [session_id, session_id]


async def test_wake_requires_session_edit_access(
    auth_client: httpx.AsyncClient, db_uri: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = _stub_ensure(monkeypatch, ONLINE_RUNNER)
    session_id = await _create_session(auth_client, user="alice@example.com")
    SqlAlchemyPermissionStore(db_uri).grant("reader@example.com", session_id, LEVEL_READ)

    for user in ("reader@example.com", "stranger@example.com"):
        denied = await auth_client.post(
            f"/v1/sessions/{session_id}/runner/wake", headers={"X-Forwarded-Email": user}
        )
        assert denied.status_code in (403, 404)
    assert calls == []

    allowed = await auth_client.post(
        f"/v1/sessions/{session_id}/runner/wake",
        headers={"X-Forwarded-Email": "alice@example.com"},
    )
    assert allowed.status_code == 202
    assert calls == [session_id]
