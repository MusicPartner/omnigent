"""Fork tests: the routes of the Settings form for a host's ACP agents.

The mock host here answers the ACP agent frames; the app and the hello handshake come from
``test_hosts_install_harness.py``.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator
from contextlib import suppress
from dataclasses import dataclass, field

import jwt
import pytest
from asgiref.testing import ApplicationCommunicator
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from httpx import ASGITransport, AsyncClient

from omnigent.errors import OmnigentError
from omnigent.host.frames import (
    CAP_ACP_AGENTS,
    HostAcpAgentsFrame,
    HostAcpAgentsResultFrame,
    decode_host_frame,
    encode_host_frame,
)
from omnigent.server import fork_picker_agents
from omnigent.server.auth import UnifiedAuthProvider
from omnigent.server.feature_flags import FeatureFlags
from omnigent.server.host_registry import HostConnection, HostRegistry
from omnigent.server.routes.hosts import create_hosts_router
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.host_store import HostStore
from tests.server.integration.test_hosts_install_harness import (  # noqa: F401
    _HOST_ID,
    _connect_mock_host,
    _enable_install_flag,
    install_app,
)

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.flaky(reruns=2, reruns_delay=1),
]

_URL = f"/v1/hosts/{_HOST_ID}/acp-agents"
_AGENT = {
    "id": "goose",
    "name": "Goose",
    "command": "goose acp",
    "model": None,
    "env_passthrough": [],
    "editable": True,
}


@dataclass
class _Mock:
    app: FastAPI
    registry: HostRegistry
    host_store: HostStore
    conversations: SqlAlchemyConversationStore
    status: str = "ok"
    asked: list[tuple[str, dict[str, object] | None]] = field(default_factory=list)

    def answer(self, frame: HostAcpAgentsFrame) -> HostAcpAgentsResultFrame:
        self.asked.append((frame.action, frame.agent))
        if self.status != "ok":
            return HostAcpAgentsResultFrame(frame.request_id, self.status, error="why not")
        changed = frame.action != "list"
        return HostAcpAgentsResultFrame(
            frame.request_id,
            "ok",
            agents=[_AGENT],
            configured_harnesses={"acp:goose": True} if changed else None,
        )


@pytest.fixture()
async def host(
    install_app: tuple[FastAPI, HostRegistry, HostStore, SqlAlchemyConversationStore],  # noqa: F811
) -> AsyncIterator[_Mock]:
    """A connected mock host that advertises the capability and answers its frames."""
    mock = _Mock(*install_app)
    comm: ApplicationCommunicator = await _connect_mock_host(mock.app, mock.registry)
    conn = mock.registry.get(_HOST_ID)
    assert conn is not None
    conn.hello.capabilities = [*conn.hello.capabilities, CAP_ACP_AGENTS]

    async def _drain() -> None:
        while True:
            output = await comm.receive_output(timeout=None)
            text = output.get("text")
            if output.get("type") != "websocket.send" or not isinstance(text, str):
                continue
            frame = decode_host_frame(text)
            if isinstance(frame, HostAcpAgentsFrame):
                reply = encode_host_frame(mock.answer(frame))
                await comm.send_input({"type": "websocket.receive", "text": reply})

    drain = asyncio.create_task(_drain())
    try:
        yield mock
    finally:
        drain.cancel()
        with suppress(asyncio.CancelledError):
            await drain
        await comm.send_input({"type": "websocket.disconnect", "code": 1000})
        await comm.wait(timeout=5.0)


def _session_token(lifetime_s: int, **claims: str) -> str:
    """A signed token; a browser session has no *claims* and lasts hours."""
    now = int(time.time())
    payload = {"sub": "owner@example.com", "iat": now, "exp": now + lifetime_s, **claims}
    return jwt.encode(payload, b"k" * 32, algorithm="HS256")


def _client(app: FastAPI) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


async def test_the_owner_lists_saves_and_deletes(host: _Mock) -> None:
    new = {"name": "Goose", "command": "goose acp", "env_passthrough": ["GOOSE_KEY"]}

    async with _client(host.app) as client:
        listed = await client.get(_URL)
        saved = await client.put(_URL, json=new)
        deleted = await client.delete(f"{_URL}/goose")

    assert listed.json() == {
        "object": "acp_agents",
        "host_id": _HOST_ID,
        "agents": [_AGENT],
    }
    # A save answers with the host's new readiness, which the server keeps.
    assert saved.json()["configured_harnesses"] == {"acp:goose": True}
    assert deleted.status_code == 200
    stored = host.host_store.get_host(_HOST_ID)
    assert stored is not None
    assert stored.configured_harnesses == {"acp:goose": True}
    assert host.asked == [
        ("list", None),
        ("save", {"id": None, "model": None, **new}),
        ("delete", {"id": "goose"}),
    ]


@pytest.mark.parametrize(("status", "code"), [("refused", 400), ("failed", 502)])
async def test_the_hosts_reason_reaches_the_person(host: _Mock, status: str, code: int) -> None:
    host.status = status

    async with _client(host.app) as client:
        response = await client.put(_URL, json={"name": "Goose", "command": "goose acp"})

    assert (response.status_code, response.json()["detail"]) == (code, "why not")


async def test_only_the_owner_in_a_signed_in_web_session(
    host: _Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(UnifiedAuthProvider, "session_cookie_name", property(lambda _: "ap_test"))
    app = FastAPI()
    app.include_router(
        create_hosts_router(
            host.registry,
            host.host_store,
            host.conversations,
            auth_provider=UnifiedAuthProvider(source="header", local_single_user=False),
        ),
        prefix="/v1",
    )

    @app.exception_handler(OmnigentError)
    async def _refused(request: Request, exc: OmnigentError) -> JSONResponse:
        return JSONResponse(status_code=exc.http_status, content={"detail": exc.message})

    # The tunnel here has no auth, so hand the host to a user a header can name.
    host.host_store.upsert_on_connect(
        _HOST_ID, "install-test-laptop", "owner@example.com", allow_host_id_reown=True
    )
    owner = {"X-Forwarded-Email": "owner@example.com"}
    signed_in = {**owner, "Cookie": f"ap_test={_session_token(8 * 3600)}"}
    stranger = {**signed_in, "X-Forwarded-Email": "someone@example.com"}
    # A runner token and a device-grant token, each sent as the session cookie.
    runner = {**owner, "Cookie": f"ap_test={_session_token(1800)}"}
    grant = _session_token(3600, grant_id="grant-1", scope="sessions")
    device = {**owner, "Cookie": f"ap_test={grant}"}
    requests = [("GET", _URL), ("PUT", _URL), ("DELETE", f"{_URL}/goose")]

    async with _client(app) as client:
        for method, url in requests:
            body = {"name": "x", "command": "x"} if method == "PUT" else None
            for headers, code in (
                ({}, 401),
                (stranger, 403),
                (owner, 403),
                (runner, 403),
                (device, 403),
            ):
                response = await client.request(method, url, headers=headers, json=body)
                assert response.status_code == code, (method, headers)
        allowed = await client.get(_URL, headers=signed_in)

    assert allowed.status_code == 200
    assert host.asked == [("list", None)]


async def test_a_change_from_an_untrusted_origin_is_refused(
    host: _Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OMNIGENT_WS_ALLOWED_ORIGINS", "https://omnigent.example")
    other = {"Origin": "https://other.example"}

    async with _client(host.app) as client:
        saved = await client.put(_URL, json={"name": "x", "command": "x"}, headers=other)
        deleted = await client.delete(f"{_URL}/goose", headers=other)

    assert (saved.status_code, deleted.status_code) == (403, 403)
    assert host.asked == []


@pytest.mark.parametrize("name", ["Grok", "Polly"])
async def test_a_name_of_the_servers_own_agents_is_refused(host: _Mock, name: str) -> None:
    async with _client(host.app) as client:
        refused = await client.put(_URL, json={"name": name, "command": "mine acp"})

    assert refused.status_code == 400
    assert "New Chat" in refused.json()["detail"]
    assert host.asked == []


async def test_new_chat_has_the_agent_before_a_save_is_answered(
    host: _Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    seeded: list[object] = []

    async def seed(connection: HostConnection) -> None:
        seeded.append(connection.hello.configured_harnesses)

    monkeypatch.setattr(fork_picker_agents, "seed_for_connection", seed)

    async with _client(host.app) as client:
        await client.get(_URL)
        assert seeded == []
        await client.put(_URL, json={"name": "Goose", "command": "goose acp"})

    assert seeded == [{"acp:goose": True}]


async def test_a_host_without_the_capability_is_not_asked(host: _Mock) -> None:
    conn = host.registry.get(_HOST_ID)
    assert conn is not None
    conn.hello.capabilities = [c for c in conn.hello.capabilities if c != CAP_ACP_AGENTS]

    async with _client(host.app) as client:
        response = await client.get(_URL)

    assert (response.status_code, response.json()["code"]) == (409, "acp_agents_unsupported")
    assert host.asked == []


async def test_the_routes_are_hidden_while_the_flag_is_off(host: _Mock) -> None:
    app = FastAPI()
    app.include_router(
        create_hosts_router(
            host.registry, host.host_store, host.conversations, feature_flags=FeatureFlags()
        ),
        prefix="/v1",
    )

    async with _client(app) as client:
        responses = [
            await client.get(_URL),
            await client.put(_URL, json={"name": "x", "command": "x"}),
            await client.delete(f"{_URL}/goose"),
        ]

    assert [response.status_code for response in responses] == [404, 404, 404]
    assert host.asked == []
