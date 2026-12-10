"""Own login on an Archestra connection: each person's passthrough key, never another's."""

from __future__ import annotations

import httpx
import pytest
from fastapi import FastAPI

from omnigent.gateway_models import AUTH_SUBSCRIPTION, AUTH_VIRTUAL_KEY, PASSTHROUGH_KEY_MISSING
from omnigent.managed_connections import (
    ManagedConnectionError,
    ManagedConnections,
    gateway_origin_text,
    openai_base_url,
)
from omnigent.passthrough_keys import STORE_PROVIDER, passthrough_key_id
from omnigent.project_connections import (
    MANAGED_CONNECTION_LABEL_KEY,
    PROJECT_CONNECTION_LABEL_KEY,
    ProjectConnectionError,
)
from omnigent.runner.managed_connection_delivery import (
    CODEX_KEY_ENV,
    CODEX_PROVIDER_ID,
    DeliveredConnection,
    claude_env,
    codex_config_overrides,
    codex_env,
    fetch_managed_connection,
)
from omnigent.server.feature_flags import resolve_feature_flags
from omnigent.server.managed_connection_broker import resolve_managed_connection
from omnigent.server.routes import sessions as sessions_facade
from omnigent.server.token_scopes import connections_scope_allows
from omnigent.stores.host_store import HostStore
from omnigent.stores.permission_store.sqlalchemy_store import SqlAlchemyPermissionStore
from tests.server.routes.test_managed_connections_api import (  # noqa: F401
    BODY,
    HOST,
    KEY,
    _as,
    app_and_service,
)

GATEWAY = "https://gateway.example.com"
ALICE_KEY = "pk-alice-1234567890abcdef"
BOB_KEY = "pk-bob-0987654321fedcba"
ARCHESTRA = {**BODY, "backend": "archestra", "harnesses": ["claude", "codex"]}
KEYS_URL = "/v1/connection-passthrough-keys"


def _host(owner: str) -> str:
    """Each person's own host: a host belongs to one user."""
    return HOST if owner == "alice" else "b" * 32


def _session(
    service: ManagedConnections,
    db_uri: str,
    *,
    owner: str,
    project_id: str,
    connection_id: str,
    family: str = "claude",
) -> str:
    """An idle session of *owner*, routed for *family* through the connection."""
    assert service.session_store is not None
    HostStore(db_uri).upsert_on_connect(_host(owner), "host", owner)
    conversation = service.session_store.create_conversation(
        host_id=_host(owner),
        workspace="/work",
        project_id=project_id,
        runner_id="runner-1",
        labels={
            PROJECT_CONNECTION_LABEL_KEY: f"{family}+isolated",
            MANAGED_CONNECTION_LABEL_KEY: connection_id,
        },
    )
    service.session_store.set_session_live_status(conversation.id, "idle")
    SqlAlchemyPermissionStore(db_uri).grant(owner, conversation.id, 4)
    return conversation.id


async def _project(client: httpx.AsyncClient, connection_id: str) -> str:
    """A project of the caller binding the connection for Claude and Codex."""
    managed = {"source": "managed", "connection_id": connection_id}
    created = await client.post(
        "/v1/projects",
        json={"name": "p", "config": {"connections": {"claude": managed, "codex": managed}}},
    )
    assert created.status_code == 200, created.text
    return created.json()["id"]


async def _shared(app: FastAPI, own_login: list[str]) -> str:
    """A shared Archestra connection an admin created, with *own_login* families."""
    async with _as(app, "root") as root:
        created = await root.post(
            "/v1/managed-connections", json={**ARCHESTRA, "shared": True, "own_login": own_login}
        )
    assert created.status_code == 200, created.text
    return created.json()["id"]


async def _ask(service: ManagedConnections, owner: str, connection_id: str, session_id: str):
    return await resolve_managed_connection(
        owner,
        store=service,
        connection_id=connection_id,
        session_id=session_id,
        host_id=_host(owner),
    )


# -- the store ----------------------------------------------------------------


def test_a_key_is_stored_encrypted_masked_and_per_gateway_origin(
    app_and_service: tuple[FastAPI, ManagedConnections],  # noqa: F811
) -> None:
    _, service = app_and_service
    keys = service.passthrough_keys
    saved = keys.set(
        {"gateway_url": "https://Gateway.example.com:443/v1/model-router", "key": ALICE_KEY},
        user_id="alice",
    )
    assert saved.gateway_origin == GATEWAY and saved.id == passthrough_key_id(GATEWAY)
    assert saved.to_response()["key"] == "****cdef"
    assert ALICE_KEY not in repr(saved) and ALICE_KEY not in repr(keys.list(user_id="alice"))
    rows = service._store.list_all(provider=STORE_PROVIDER)
    assert len(rows) == 1 and ALICE_KEY not in repr(rows[0]) and not rows[0].secret
    # Any URL of the same origin finds the key; a replacement overwrites it.
    assert keys.key_for(GATEWAY + "/v1/anthropic", user_id="alice") == ALICE_KEY
    keys.set({"gateway_url": GATEWAY, "key": "pk-alice-new-1234567890"}, user_id="alice")
    assert [k.to_response()["key"] for k in keys.list(user_id="alice")] == ["****7890"]
    assert keys.key_for("https://other.example.com", user_id="alice") is None


def test_one_person_never_reads_uses_or_deletes_anothers_key(
    app_and_service: tuple[FastAPI, ManagedConnections],  # noqa: F811
) -> None:
    _, service = app_and_service
    keys = service.passthrough_keys
    saved = keys.set({"gateway_url": GATEWAY, "key": ALICE_KEY}, user_id="alice")
    assert keys.list(user_id="bob") == []
    assert keys.get(saved.id, user_id="bob") is None
    assert keys.key_for(GATEWAY, user_id="bob") is None
    assert keys.delete(saved.id, user_id="bob") is None
    assert keys.key_for(GATEWAY, user_id="alice") == ALICE_KEY
    removed = keys.delete(saved.id, user_id="alice")
    assert removed is not None and removed.gateway_origin == GATEWAY
    assert keys.key_for(GATEWAY, user_id="alice") is None


@pytest.mark.parametrize(
    "body",
    [
        {"gateway_url": "http://gateway.example.com", "key": ALICE_KEY},
        {"gateway_url": GATEWAY, "key": "has space"},
        {"gateway_url": GATEWAY, "key": ""},
        {"gateway_url": GATEWAY, "key": ALICE_KEY, "user": "bob"},
    ],
)
def test_an_invalid_key_or_gateway_is_refused(
    app_and_service: tuple[FastAPI, ManagedConnections],  # noqa: F811
    body: dict[str, str],
) -> None:
    with pytest.raises(ManagedConnectionError):
        app_and_service[1].passthrough_keys.set(body, user_id="alice")


def test_gateway_origin_and_the_openai_proxy_url() -> None:
    assert gateway_origin_text("http://localhost:9000/v1") == "http://localhost:9000"
    assert openai_base_url("archestra", GATEWAY, "") == f"{GATEWAY}/v1/openai"
    profile = "11111111-2222-3333-4444-555555555555"
    assert (
        openai_base_url("archestra", GATEWAY, f"/v1/model-router/{profile}")
        == f"{GATEWAY}/v1/openai/{profile}"
    )
    assert openai_base_url("litellm", GATEWAY, "") == ""


# -- validation -----------------------------------------------------------------


def test_own_login_is_stored_for_shared_and_personal_archestra_connections(
    app_and_service: tuple[FastAPI, ManagedConnections],  # noqa: F811
) -> None:
    _, service = app_and_service
    shared = service.create(
        {**ARCHESTRA, "shared": True, "own_login": ["claude"]}, user_id="root", allow_shared=True
    )
    personal = service.create(
        {**ARCHESTRA, "own_login": ["claude", "codex"]}, user_id="alice", allow_shared=False
    )
    assert shared.to_response()["own_login"] == ["claude"]
    assert shared.to_response()["gateway_origin"] == GATEWAY
    assert shared.auth_mode == AUTH_VIRTUAL_KEY
    assert personal.own_login == ("claude", "codex")
    cleared = service.update(personal.id, {"own_login": []}, user_id="alice", is_admin=False)
    assert cleared is not None and cleared.own_login == ()


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({"backend": "litellm", "own_login": ["claude"]}, "Archestra"),
        ({"own_login": ["copilot"], "harnesses": ["copilot"]}, "Copilot cannot use own login"),
        ({"own_login": ["gemini"]}, "own_login must be"),
        ({"own_login": "claude"}, "own_login must be"),
        ({"own_login": ["codex"], "harnesses": ["claude"]}, "not one of the connection's"),
        (
            {"own_login": ["claude"], "harnesses": ["claude"], "auth_mode": AUTH_SUBSCRIPTION},
            "not both",
        ),
    ],
)
def test_own_login_that_cannot_work_is_refused(
    app_and_service: tuple[FastAPI, ManagedConnections],  # noqa: F811
    fields: dict[str, object],
    message: str,
) -> None:
    with pytest.raises(ManagedConnectionError, match=message):
        app_and_service[1].create({**ARCHESTRA, **fields}, user_id="alice", allow_shared=False)


def test_an_update_cannot_leave_own_login_without_its_harness_or_archestra(
    app_and_service: tuple[FastAPI, ManagedConnections],  # noqa: F811
) -> None:
    _, service = app_and_service
    created = service.create(
        {**ARCHESTRA, "own_login": ["codex"]}, user_id="alice", allow_shared=False
    )
    for body in ({"harnesses": ["claude"]}, {"backend": "litellm"}):
        with pytest.raises(ManagedConnectionError):
            service.update(created.id, body, user_id="alice", is_admin=False)


# -- the session credential reply -------------------------------------------------


async def test_each_owner_gets_their_own_key_and_other_families_the_connection_key(
    app_and_service: tuple[FastAPI, ManagedConnections],  # noqa: F811
    db_uri: str,
) -> None:
    app, service = app_and_service
    connection = await _shared(app, ["claude"])
    service.passthrough_keys.set({"gateway_url": GATEWAY, "key": ALICE_KEY}, user_id="alice")
    service.passthrough_keys.set({"gateway_url": GATEWAY, "key": BOB_KEY}, user_id="bob")
    sessions: dict[tuple[str, str], str] = {}
    for user in ("alice", "bob"):
        async with _as(app, user) as client:
            project = await _project(client, connection)
        for family in ("claude", "codex"):
            sessions[user, family] = _session(
                service,
                db_uri,
                owner=user,
                project_id=project,
                connection_id=connection,
                family=family,
            )

    alice = await _ask(service, "alice", connection, sessions["alice", "claude"])
    bob = await _ask(service, "bob", connection, sessions["bob", "claude"])
    codex = await _ask(service, "alice", connection, sessions["alice", "codex"])

    assert alice is not None and bob is not None and codex is not None
    assert (alice["api_key"], alice["auth_mode"]) == (ALICE_KEY, AUTH_SUBSCRIPTION)
    assert (bob["api_key"], bob["auth_mode"]) == (BOB_KEY, AUTH_SUBSCRIPTION)
    assert alice["anthropic_base_url"] == f"{GATEWAY}/v1/anthropic"
    # Codex is not on own login here: it keeps the connection's virtual key.
    assert (codex["api_key"], codex["auth_mode"]) == (KEY, AUTH_VIRTUAL_KEY)
    assert codex["openai_base_url"] == f"{GATEWAY}/v1/openai"


async def test_an_owner_without_a_key_is_refused_and_never_given_another_key(
    app_and_service: tuple[FastAPI, ManagedConnections],  # noqa: F811
    db_uri: str,
) -> None:
    app, service = app_and_service
    connection = await _shared(app, ["claude", "codex"])
    # Bob and the admin have keys; Alice, the session owner, has none.
    service.passthrough_keys.set({"gateway_url": GATEWAY, "key": BOB_KEY}, user_id="bob")
    service.passthrough_keys.set(
        {"gateway_url": GATEWAY, "key": "pk-root-1234567890abcdef"}, user_id="root"
    )
    service.passthrough_keys.set(
        {"gateway_url": "https://other.example.com", "key": ALICE_KEY}, user_id="alice"
    )
    async with _as(app, "alice") as client:
        project = await _project(client, connection)
    for family in ("claude", "codex"):
        session = _session(
            service,
            db_uri,
            owner="alice",
            project_id=project,
            connection_id=connection,
            family=family,
        )
        reply = await _ask(service, "alice", connection, session)
        assert reply == {
            "connected": False,
            "problem": PASSTHROUGH_KEY_MISSING,
            "family": family,
            "gateway_origin": GATEWAY,
        }
        assert KEY not in repr(reply) and BOB_KEY not in repr(reply)


async def test_a_stored_subscription_connection_keeps_delivering_its_own_key(
    app_and_service: tuple[FastAPI, ManagedConnections],  # noqa: F811
    db_uri: str,
) -> None:
    app, service = app_and_service
    async with _as(app, "alice") as alice:
        created = await alice.post(
            "/v1/managed-connections",
            json={**BODY, "backend": "archestra", "auth_mode": AUTH_SUBSCRIPTION},
        )
        assert created.status_code == 200, created.text
        body = created.json()
        managed = {"source": "managed", "connection_id": body["id"]}
        project = (
            await alice.post(
                "/v1/projects", json={"name": "p", "config": {"connections": {"claude": managed}}}
            )
        ).json()["id"]
    assert (body["auth_mode"], body["own_login"], body["harnesses"]) == (
        AUTH_SUBSCRIPTION,
        [],
        ["claude"],
    )
    # A personal key for the same gateway does not replace the connection's own.
    service.passthrough_keys.set({"gateway_url": GATEWAY, "key": ALICE_KEY}, user_id="alice")
    session = _session(
        service, db_uri, owner="alice", project_id=project, connection_id=body["id"]
    )
    reply = await _ask(service, "alice", body["id"], session)
    assert reply is not None
    assert (reply["api_key"], reply["auth_mode"]) == (KEY, AUTH_SUBSCRIPTION)


# -- the routes and the sweep -------------------------------------------------------


async def test_the_key_routes_serve_only_the_callers_own_masked_keys(
    app_and_service: tuple[FastAPI, ManagedConnections],  # noqa: F811
) -> None:
    app, _ = app_and_service
    async with _as(app, "alice") as alice, _as(app, "bob") as bob, _as(app, "root") as root:
        saved = await alice.put(KEYS_URL, json={"gateway_url": GATEWAY, "key": ALICE_KEY})
        assert saved.status_code == 200, saved.text
        key_id = saved.json()["id"]
        listed = await alice.get(KEYS_URL)
        assert [k["gateway_origin"] for k in listed.json()["data"]] == [GATEWAY]
        assert listed.json()["data"][0]["key"] == "****cdef"
        assert ALICE_KEY not in saved.text + listed.text
        for other in (bob, root):
            assert (await other.get(KEYS_URL)).json()["data"] == []
            assert (await other.delete(f"{KEYS_URL}/{key_id}")).status_code == 404
        assert (await alice.put(KEYS_URL, json={"gateway_url": GATEWAY})).status_code == 400
        removed = await alice.delete(f"{KEYS_URL}/{key_id}")
        assert removed.json()["deleted"] is True
        assert (await alice.get(KEYS_URL)).json()["data"] == []


async def test_the_key_routes_are_absent_while_the_release_flag_is_off(
    app_and_service: tuple[FastAPI, ManagedConnections],  # noqa: F811
) -> None:
    app, _ = app_and_service
    app.state.feature_flags = resolve_feature_flags({})
    async with _as(app, "alice") as alice:
        assert (await alice.get(KEYS_URL)).status_code == 404
        put = await alice.put(KEYS_URL, json={"gateway_url": GATEWAY, "key": ALICE_KEY})
        assert put.status_code == 404
        assert (await alice.delete(f"{KEYS_URL}/abc")).status_code == 404


def test_a_connections_scoped_token_does_not_reach_personal_keys() -> None:
    for method in ("GET", "PUT", "DELETE"):
        assert not connections_scope_allows(method, KEYS_URL)
        assert not connections_scope_allows(method, f"{KEYS_URL}/abc")


async def test_a_key_change_restarts_only_that_persons_own_login_sessions(
    app_and_service: tuple[FastAPI, ManagedConnections],  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app, service = app_and_service
    app.state.host_registry = object()
    ended: list[str] = []

    async def stop(session_id: str, *_args: object, **_kwargs: object) -> bool:
        ended.append(session_id)
        return True

    monkeypatch.setattr(sessions_facade, "_stop_session_host_runner", stop)
    connection = await _shared(app, ["claude"])
    sessions: dict[tuple[str, str], str] = {}
    for user in ("alice", "bob"):
        async with _as(app, user) as client:
            project = await _project(client, connection)
        for family in ("claude", "codex"):
            sessions[user, family] = _session(
                service,
                db_uri,
                owner=user,
                project_id=project,
                connection_id=connection,
                family=family,
            )

    async with _as(app, "alice") as alice:
        saved = await alice.put(KEYS_URL, json={"gateway_url": GATEWAY, "key": ALICE_KEY})
        assert saved.json()["sessions"]["restarted"] == 1
        # Bob's sessions and Alice's Codex session (on the connection's key) keep running.
        assert ended == [sessions["alice", "claude"]]
        other = await alice.put(
            KEYS_URL, json={"gateway_url": "https://other.example.com", "key": ALICE_KEY}
        )
        assert other.json()["sessions"]["affected"] == 0
        removed = await alice.delete(f"{KEYS_URL}/{saved.json()['id']}")
        assert removed.json()["sessions"]["restarted"] == 1
    assert ended == [sessions["alice", "claude"]] * 2


# -- runner delivery -----------------------------------------------------------------


def _own_login(**fields: object) -> DeliveredConnection:
    values: dict[str, object] = {
        "connection_id": "c1",
        "base_url": f"{GATEWAY}/v1/model-router",
        "api_key": ALICE_KEY,
        "models": ({"id": "openai:gpt-6-luna", "default": True, "context_window": 1000},),
        "anthropic_base_url": f"{GATEWAY}/v1/anthropic",
        "auth_mode": AUTH_SUBSCRIPTION,
        "headers": (("X-Archestra-Session-Id", "s1"),),
        "openai_base_url": f"{GATEWAY}/v1/openai",
        **fields,
    }
    return DeliveredConnection(**values)  # type: ignore[arg-type]


def test_codex_on_own_login_keeps_its_login_and_sends_the_key_as_a_header() -> None:
    connection = _own_login()
    overrides = codex_config_overrides(connection)
    provider = overrides[-1]
    assert overrides[0] == f'model_provider="{CODEX_PROVIDER_ID}"'
    # The OpenAI proxy takes the bare model name.
    assert 'model="gpt-6-luna"' in overrides
    assert f'base_url="{GATEWAY}/v1/openai"' in provider
    assert "requires_openai_auth=true" in provider and "env_key" not in provider
    assert f'env_http_headers={{"X-Archestra-Virtual-Key"="{CODEX_KEY_ENV}"}}' in provider
    assert '"X-Archestra-Agent-Id"="openai_codex"' in provider
    assert '"X-Archestra-Session-Id"="s1"' in provider and 'wire_api="responses"' in provider
    # The key is only in the environment the provider's header reads.
    assert ALICE_KEY not in "".join(overrides)
    assert codex_env(connection) == {CODEX_KEY_ENV: ALICE_KEY}


def test_codex_on_the_connection_key_is_unchanged() -> None:
    provider = codex_config_overrides(_own_login(auth_mode=AUTH_VIRTUAL_KEY))[-1]
    assert f'base_url="{GATEWAY}/v1/model-router"' in provider
    assert f'env_key="{CODEX_KEY_ENV}"' in provider
    assert "requires_openai_auth" not in provider and "X-Archestra-Agent-Id" not in provider


def test_claude_on_own_login_gets_headers_only() -> None:
    env = claude_env(_own_login(models=()))
    assert env["ANTHROPIC_BASE_URL"] == f"{GATEWAY}/v1/anthropic"
    assert "ANTHROPIC_AUTH_TOKEN" not in env and "ANTHROPIC_API_KEY" not in env
    assert f"X-Archestra-Virtual-Key: {ALICE_KEY}" in env["ANTHROPIC_CUSTOM_HEADERS"]


async def test_a_missing_key_refuses_the_launch_and_names_the_settings_page() -> None:
    reply = {
        "connected": False,
        "problem": PASSTHROUGH_KEY_MISSING,
        "family": "codex",
        "gateway_origin": GATEWAY,
    }
    transport = httpx.MockTransport(lambda _request: httpx.Response(200, json=reply))
    async with httpx.AsyncClient(transport=transport) as client:
        with pytest.raises(ProjectConnectionError) as refused:
            await fetch_managed_connection(
                "c1",
                session_id="s1",
                server_url="http://server.example.com",
                client=client,
                environ={"OMNIGENT_HOST_ID": "h1", "OMNIGENT_HOST_TOKEN": "t"},
            )
    message = refused.value.message
    assert "Settings > Connections" in message and "Codex" in message and GATEWAY in message
    assert "not started on the connection's key" in message
