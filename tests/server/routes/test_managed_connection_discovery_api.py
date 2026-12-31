"""Discover and test a managed connection's models through the API, against a fake gateway."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import httpx
import pytest
from fastapi import FastAPI, Request
from starlette.requests import HTTPConnection

from omnigent.gateway_discovery import GatewayPolicy
from omnigent.managed_connections import ManagedConnections
from omnigent.project_connection_models import project_model_options_for_session
from omnigent.runtime.agent_cache import AgentCache
from omnigent.server.app import create_app
from omnigent.server.auth import LEVEL_OWNER, AuthProvider
from omnigent.server.routes import managed_connections as routes
from omnigent.server.routes.sessions import _get_session_snapshot
from omnigent.stores.agent_store.sqlalchemy_store import SqlAlchemyAgentStore
from omnigent.stores.artifact_store.local import LocalArtifactStore
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.credential_store.local_cipher import (
    CREDENTIAL_LOCAL_KEY_ENV_VAR,
    generate_local_key,
)
from omnigent.stores.file_store.sqlalchemy_store import SqlAlchemyFileStore
from omnigent.stores.permission_store.sqlalchemy_store import SqlAlchemyPermissionStore
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from tests._helpers.managed_route import routed_labels
from tests.server.routes.test_fork_connection_passthrough import _with_gateway
from tests.server.test_managed_connection_broker import BODY as WORLD_BODY
from tests.server.test_managed_connection_broker import World

KEY = "sk-inference-1234567890abcdef"
ORIGIN = "https://gateway.example.com"
BODY = {"name": "Team", "gateway_url": ORIGIN, "route": "/v1", "api_key": KEY}
ALLOW = {"managed_connections": {"allowed_gateway_origins": [ORIGIN]}}


class _HeaderAuth(AuthProvider):
    def get_user_id(self, request: HTTPConnection) -> str | None:
        return request.headers.get("x-test-user")


class _Gateway:
    """A generic OpenAI-compatible gateway that records what it receives."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.url.path == "/v1/models":
            return httpx.Response(
                200, json={"data": [{"id": "gpt-6-luna"}, {"id": "claude-haiku-5"}]}
            )
        if request.url.path == "/v1/responses":
            return httpx.Response(200, json={"output_text": "OK"})
        return httpx.Response(404, json={"error": "no route"})


def _app(
    db_uri: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    server_config: dict[str, Any],
) -> tuple[FastAPI, ManagedConnections]:
    artifact_store = LocalArtifactStore(str(tmp_path / "artifacts"))
    permissions = SqlAlchemyPermissionStore(db_uri)
    permissions.ensure_user("alice")
    monkeypatch.setenv(CREDENTIAL_LOCAL_KEY_ENV_VAR, generate_local_key())
    app = create_app(
        agent_store=SqlAlchemyAgentStore(db_uri),
        file_store=SqlAlchemyFileStore(db_uri),
        conversation_store=SqlAlchemyConversationStore(db_uri),
        artifact_store=artifact_store,
        agent_cache=AgentCache(artifact_store=artifact_store, cache_dir=tmp_path / "cache"),
        project_store=SqlAlchemyProjectStore(db_uri),
        permission_store=permissions,
        auth_provider=_HeaderAuth(),
        server_config=server_config,
    )
    return app, app.state.managed_connections_store


def _client(app: FastAPI) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://test",
        headers={"x-test-user": "alice"},
    )


@pytest.fixture()
def gateway() -> _Gateway:
    return _Gateway()


@pytest.fixture()
def app(
    runtime_init: None,
    db_uri: str,
    tmp_path: Path,
    gateway: _Gateway,
    monkeypatch: pytest.MonkeyPatch,
) -> FastAPI:
    monkeypatch.delenv("OMNIGENT_LOCAL_SINGLE_USER", raising=False)
    app, service = _app(db_uri, tmp_path, monkeypatch, server_config=ALLOW)
    service.gateway_transport = httpx.MockTransport(gateway)
    return app


def _lists_nothing(db_uri: str, saved: list[str], *, enforce: bool) -> tuple[World, str]:
    """A claude binding of a connection whose gateway listing names no model."""
    world = World(db_uri)
    _with_gateway(world.service, [])
    body = {**WORLD_BODY, "models": [{"id": model} for model in saved]}
    cid = world.service.create(body, user_id="owner", allow_shared=False).id
    assert world.service.discover(cid, user_id="owner") is not None
    binding = {"source": "managed", "connection_id": cid, "enforce": enforce}
    return world, world.project("owner", {"connections": {"claude": binding}})


@pytest.mark.parametrize(
    ("saved", "enforce", "expected"),
    [
        (["claude-saved"], True, ["claude-saved"]),
        ([], True, []),
        # Not enforced: the host's own access stays allowed, and so does its catalog.
        ([], False, ["host-model"]),
    ],
)
def test_a_gateway_that_lists_nothing_offers_the_saved_models_or_none(
    db_uri: str, saved: list[str], enforce: bool, expected: list[str]
) -> None:
    world, project_id = _lists_nothing(db_uri, saved, enforce=enforce)
    rows = project_model_options_for_session(
        world.projects,
        project_id=project_id,
        user_id="owner",
        harness="claude-native",
        options=[{"id": "host-model"}],
        managed_connections=world.service,
    )
    assert [row["id"] for row in rows] == expected


async def test_a_session_without_connection_models_says_so_and_asks_no_host(
    runtime_init: None, db_uri: str
) -> None:
    world, project_id = _lists_nothing(db_uri, [], enforce=True)
    conv = world.sessions.create_conversation(
        agent_id="ag_" + "0" * 32,
        project_id=project_id,
        harness_override="claude-native",
        labels=routed_labels("claude+isolated", "a" * 32),
    )
    world.permissions.grant("owner", conv.id, LEVEL_OWNER)
    state = SimpleNamespace(
        project_store=world.projects,
        permission_store=world.permissions,
        conversation_store=world.sessions,
        managed_connections_store=world.service,
    )
    request = cast(Request, SimpleNamespace(app=SimpleNamespace(state=state)))
    snapshot = await _get_session_snapshot(world.sessions, conv.id, request=request)
    assert snapshot.model_options == []
    # The web probes the host for its own list unless the server decides the models.
    assert snapshot.inference_configured
    assert snapshot.inference_error and "gateway lists none" in snapshot.inference_error


async def test_saving_picks_defaults_and_discover_lists_the_gateway(
    app: FastAPI, gateway: _Gateway
) -> None:
    async with _client(app) as client:
        created = (await client.post("/v1/managed-connections", json=BODY)).json()
        assert created["auto_models"]["status"] == "ok"
        assert {m["id"] for m in created["models"]} == {"gpt-6-luna", "claude-haiku-5"}

        found = await client.post(f"/v1/managed-connections/{created['id']}/discover")
        assert found.status_code == 200
        body = found.json()
        by_id = {m["id"]: m for m in body["models"]}
        assert by_id["gpt-6-luna"]["harnesses"] == ["codex", "copilot"]
        assert by_id["gpt-6-luna"]["wire_api"] == "responses"
        assert by_id["claude-haiku-5"]["vendor_family"] == "anthropic"
        assert body["suggested_defaults"] == {
            "claude": "claude-haiku-5",
            "codex": "gpt-6-luna",
            "copilot": "gpt-6-luna",
        }
        assert KEY not in found.text
    # Discovery read models only: no completion was sent.
    assert {r.url.path for r in gateway.requests} == {"/v1/models"}


async def test_discover_reports_configured_models_the_gateway_no_longer_lists(
    app: FastAPI,
) -> None:
    gone = {"id": "gpt-5-retired", "harnesses": ["codex"], "default": True}
    async with _client(app) as client:
        created = (
            await client.post("/v1/managed-connections", json={**BODY, "models": [gone]})
        ).json()
        body = (await client.post(f"/v1/managed-connections/{created['id']}/discover")).json()
    assert body["unlisted"] == ["gpt-5-retired"]


async def test_a_model_test_needs_confirmation_and_sends_one_prompt(
    app: FastAPI, gateway: _Gateway
) -> None:
    async with _client(app) as client:
        created = (await client.post("/v1/managed-connections", json=BODY)).json()
        url = f"/v1/managed-connections/{created['id']}/test"
        gateway.requests.clear()
        refused = await client.post(url, json={"model": "gpt-6-luna", "api": "responses"})
        assert refused.status_code == 400
        assert gateway.requests == []
        result = await client.post(
            url, json={"model": "gpt-6-luna", "api": "responses", "confirm": True}
        )
    assert result.status_code == 200
    assert result.json()["ok"] is True
    assert KEY not in result.text
    (request,) = gateway.requests
    assert request.url.path == "/v1/responses"
    assert json.loads(request.content)["model"] == "gpt-6-luna"


async def test_discover_and_test_share_one_limit_per_user(
    app: FastAPI, gateway: _Gateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = 100.0
    monkeypatch.setattr(routes, "monotonic", lambda: now)
    monkeypatch.setattr(routes, "_GATEWAY_CALLS_PER_MINUTE", 2)
    test = {"model": "gpt-6-luna", "api": "responses", "confirm": True}
    async with _client(app) as client:
        created = (await client.post("/v1/managed-connections", json=BODY)).json()
        base = f"/v1/managed-connections/{created['id']}"
        # A request the route refuses itself reaches no gateway and does not count.
        unconfirmed = await client.post(f"{base}/test", json={**test, "confirm": False})
        assert unconfirmed.status_code == 400
        assert (await client.post(f"{base}/discover")).status_code == 200
        now += 20
        assert (await client.post(f"{base}/test", json=test)).status_code == 200
        gateway.requests.clear()
        for path, body in (("discover", None), ("test", test)):
            refused = await client.post(f"{base}/{path}", json=body)
            assert (refused.status_code, refused.headers["retry-after"]) == (429, "40")
        assert gateway.requests == []
        other = await client.post(f"{base}/discover", headers={"x-test-user": "bob"})
        assert other.status_code == 404
        now += 40
        assert (await client.post(f"{base}/discover")).status_code == 200


async def test_an_unlisted_gateway_is_refused_on_save(app: FastAPI) -> None:
    async with _client(app) as client:
        response = await client.post(
            "/v1/managed-connections", json={**BODY, "gateway_url": "https://other.example.com"}
        )
    assert response.status_code == 403
    assert "has not allowed this gateway" in response.text


async def test_a_connection_that_left_the_list_can_be_moved_to_a_listed_gateway(
    app: FastAPI, gateway: _Gateway
) -> None:
    service = app.state.managed_connections_store
    listed, service.gateway_policy = service.gateway_policy, GatewayPolicy()
    old = {**BODY, "gateway_url": "https://other.example.com"}
    created = service.create(old, user_id="alice", allow_shared=False)
    service.gateway_policy = listed
    async with _client(app) as client:
        path = f"/v1/managed-connections/{created.id}"
        found = await client.post(f"{path}/discover")
        assert found.status_code == 403 and "has not allowed this gateway" in found.text
        assert gateway.requests == []
        moved = await client.patch(path, json={"gateway_url": ORIGIN, "api_key": KEY})
        assert moved.status_code == 200, moved.text
        assert (await client.post(f"{path}/discover")).status_code == 200


async def test_without_an_allow_list_the_server_calls_no_gateway(
    runtime_init: None,
    db_uri: str,
    tmp_path: Path,
    gateway: _Gateway,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("OMNIGENT_LOCAL_SINGLE_USER", raising=False)
    app, service = _app(db_uri, tmp_path, monkeypatch, server_config={})
    service.gateway_transport = httpx.MockTransport(gateway)
    async with _client(app) as client:
        created = (await client.post("/v1/managed-connections", json=BODY)).json()
        assert created["auto_models"]["status"] == "unavailable"
        found = await client.post(f"/v1/managed-connections/{created['id']}/discover")
        assert found.status_code == 400
        assert "allowed_gateway_origins" in found.text
    assert gateway.requests == []


@pytest.mark.parametrize(("config", "is_set"), [(ALLOW, True), ({}, False)])
async def test_a_server_without_a_gateway_list_says_so(
    config: dict[str, Any],
    is_set: bool,
    runtime_init: None,
    db_uri: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    app, _ = _app(db_uri, tmp_path, monkeypatch, server_config=config)
    assert ("No gateway list is set" in caplog.text) is not is_set
    async with _client(app) as client:
        listed = (await client.get("/v1/managed-connections")).json()
    assert listed == {"object": "list", "data": [], "gateway_list_set": is_set}
