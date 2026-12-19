from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI

from omnigent.runtime import set_runner_client
from omnigent.server.routes import sessions
from omnigent.server.routes._sessions import orchestration
from omnigent.server.routes._sessions.helpers import _HostLaunchAttempt
from omnigent.server.routes.sessions import routes_events
from tests.server.integration.test_session_host_launch import (
    _connect_host,
    _inline_launch_session,
    _post_hello,
)
from tests.server.integration.test_session_host_launch import (
    app as app,
)


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["alive", "dead"])
async def test_runner_after_connect_timeout(
    app: FastAPI, client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch, status: str
) -> None:
    comm = await _connect_host(app)
    session = await _inline_launch_session(client, comm)
    set_runner_client(None)
    monkeypatch.setattr(sessions, "_HOST_BOUND_RUNNER_CONNECT_GRACE_S", 0.01)
    monkeypatch.setattr(routes_events, "_HOST_RELAUNCH_RUNNER_CONNECT_TIMEOUT_S", 0.02)
    monkeypatch.setattr(
        orchestration, "_query_host_runner_status", AsyncMock(return_value="alive")
    )
    monkeypatch.setattr(routes_events, "_query_host_runner_status", AsyncMock(return_value=status))
    launch = AsyncMock(return_value=_HostLaunchAttempt("replacement"))
    monkeypatch.setattr(routes_events, "_launch_runner_on_host", launch)
    try:
        response = await _post_hello(client, session["id"])
        if status == "alive":
            launch.assert_not_awaited()
            assert response.status_code == 503
        else:
            launch.assert_awaited_once()
    finally:
        comm.stop()
