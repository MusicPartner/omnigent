"""Per-family access modes: the connection's key, own login or each person's personal chat key."""

from __future__ import annotations

import functools
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from omnigent.gateway_discovery import GatewayPolicy
from omnigent.gateway_models import (
    ACCESS_CAPABILITIES,
    ACCESS_CONNECTION_KEY,
    ACCESS_OWN_LOGIN,
    ACCESS_PERSONAL_KEY,
    AUTH_SUBSCRIPTION,
    AUTH_VIRTUAL_KEY,
    HARNESS_FAMILIES,
    KEY_KIND_PASSTHROUGH,
    KEY_KIND_PERSONAL,
    OWN_LOGIN_FAMILIES,
    PASSTHROUGH_KEY_MISSING,
    PERSONAL_KEY_MISSING,
    access_capabilities_response,
    allowed_access_modes,
)
from omnigent.inner.copilot_provider import KEY_ENV, provider_from_env
from omnigent.managed_connections import STORE_PROVIDER, ManagedConnectionError, ManagedConnections
from omnigent.person_keys import STORE_PROVIDER as KEYS_PROVIDER
from omnigent.person_keys import families_for_kind, person_key_id
from omnigent.project_connections import (
    MANAGED_CONNECTION_LABEL_KEY,
    PROJECT_CONNECTION_LABEL_KEY,
    ProjectConnectionError,
)
from omnigent.runner import harness_connection
from omnigent.runner.managed_connection_delivery import fetch_managed_connection
from omnigent.server.managed_connection_broker import resolve_managed_connection
from omnigent.server.routes import sessions as sessions_facade
from omnigent.server.routes._sessions import orchestration
from omnigent.server.routes._sessions.helpers import _last_task_error_from_labels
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
ALICE_CHAT = "vk-alice-chat-1234567890abcdef"
ALICE_COPILOT = "vk-alice-copilot-1234567890abcd"
BOB_CHAT = "vk-bob-chat-0987654321fedcba"
ALICE_PASS = "pk-alice-1234567890abcdef"
ARCHESTRA = {**BODY, "backend": "archestra"}
KEYLESS = {k: v for k, v in ARCHESTRA.items() if k != "api_key"}
EVERY_PERSONAL = dict.fromkeys(HARNESS_FAMILIES, ACCESS_PERSONAL_KEY)
KEYS_URL = "/v1/connection-keys"
LEGACY_KEYS_URL = "/v1/connection-passthrough-keys"


def _host(owner: str) -> str:
    return HOST if owner == "alice" else "b" * 32


def _session(
    service: ManagedConnections,
    db_uri: str,
    *,
    owner: str,
    project_id: str,
    connection_id: str,
    family: str,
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


async def _shared(app: FastAPI, **fields: Any) -> str:
    async with _as(app, "root") as root:
        created = await root.post(
            "/v1/managed-connections", json={**ARCHESTRA, "shared": True, **fields}
        )
    assert created.status_code == 200, created.text
    return created.json()["id"]


async def _project(app: FastAPI, user: str, connection_id: str) -> str:
    managed = {"source": "managed", "connection_id": connection_id}
    async with _as(app, user) as client:
        created = await client.post(
            "/v1/projects",
            json={
                "name": "p",
                "config": {"connections": dict.fromkeys(HARNESS_FAMILIES, managed)},
            },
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


def _personal(service: ManagedConnections, user: str, family: str, key: str) -> None:
    service.person_keys.set(
        {"gateway_url": GATEWAY, "key": key, "kind": KEY_KIND_PERSONAL, "family": family},
        user_id=user,
    )


# -- the capability matrix -------------------------------------------------------


def test_the_matrix_allows_each_mode_only_where_its_delivery_works() -> None:
    assert allowed_access_modes("generic", "claude") == (ACCESS_CONNECTION_KEY,)
    assert allowed_access_modes("litellm", "copilot") == (
        ACCESS_CONNECTION_KEY,
        ACCESS_PERSONAL_KEY,
    )
    for family in ("claude", "codex"):
        assert ACCESS_OWN_LOGIN in allowed_access_modes("archestra", family)
    # Copilot cannot forward its sign-in; a personal chat key is delivered like any key.
    assert allowed_access_modes("archestra", "copilot") == (
        ACCESS_CONNECTION_KEY,
        ACCESS_PERSONAL_KEY,
    )
    assert allowed_access_modes("unknown", "claude") == ()
    assert OWN_LOGIN_FAMILIES == ("claude", "codex")
    for families in ACCESS_CAPABILITIES.values():
        assert set(families) == set(HARNESS_FAMILIES)
        # The connection's key is every family's default.
        assert all(modes[0] == ACCESS_CONNECTION_KEY for modes in families.values())
    assert families_for_kind(KEY_KIND_PASSTHROUGH) == ("claude", "codex")
    assert families_for_kind(KEY_KIND_PERSONAL) == HARNESS_FAMILIES


async def test_the_capabilities_route_returns_the_matrix(
    app_and_service: tuple[FastAPI, ManagedConnections],  # noqa: F811
) -> None:
    app, _ = app_and_service
    async with _as(app, "alice") as alice:
        found = (await alice.get("/v1/connection-capabilities")).json()
    assert found == {"object": "connection_capabilities", **access_capabilities_response()}
    assert found["backends"]["archestra"]["copilot"] == [
        ACCESS_CONNECTION_KEY,
        ACCESS_PERSONAL_KEY,
    ]
    assert [f["id"] for f in found["families"]] == list(HARNESS_FAMILIES)
    assert found["key_kinds"] == {
        ACCESS_OWN_LOGIN: KEY_KIND_PASSTHROUGH,
        ACCESS_PERSONAL_KEY: KEY_KIND_PERSONAL,
    }


# -- validation and the connection's own key ---------------------------------------


def test_access_is_stored_per_family_and_reported_for_every_served_family(
    app_and_service: tuple[FastAPI, ManagedConnections],  # noqa: F811
) -> None:
    _, service = app_and_service
    created = service.create(
        {**ARCHESTRA, "access": {"claude": ACCESS_OWN_LOGIN, "copilot": ACCESS_PERSONAL_KEY}},
        user_id="alice",
        allow_shared=False,
    )
    body = created.to_response()
    assert body["access"] == {
        "claude": ACCESS_OWN_LOGIN,
        "codex": ACCESS_CONNECTION_KEY,
        "copilot": ACCESS_PERSONAL_KEY,
    }
    # The older field still names the own-login families.
    assert body["own_login"] == ["claude"] and body["api_key_kind"] == "inference"
    litellm = service.create(
        {**BODY, "backend": "litellm", "access": {"codex": ACCESS_PERSONAL_KEY}},
        user_id="alice",
        allow_shared=False,
    )
    assert litellm.access_for("codex") == ACCESS_PERSONAL_KEY


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({"access": {"copilot": ACCESS_OWN_LOGIN}}, "Copilot cannot use own login"),
        ({"backend": "litellm", "access": {"claude": ACCESS_OWN_LOGIN}}, "Archestra"),
        ({"backend": "generic", "access": {"claude": ACCESS_PERSONAL_KEY}}, "cannot use"),
        ({"access": {"claude": "shared_login"}}, "access must map"),
        ({"access": {"gemini": ACCESS_PERSONAL_KEY}}, "access must map"),
        ({"access": ["claude"]}, "access must map"),
        (
            {"access": {"codex": ACCESS_PERSONAL_KEY}, "harnesses": ["claude"]},
            "not one of the connection's",
        ),
        ({"access": {"claude": ACCESS_OWN_LOGIN}, "own_login": ["codex"]}, "disagree"),
    ],
)
def test_access_the_matrix_does_not_allow_is_refused(
    app_and_service: tuple[FastAPI, ManagedConnections],  # noqa: F811
    fields: dict[str, object],
    message: str,
) -> None:
    with pytest.raises(ManagedConnectionError, match=message):
        app_and_service[1].create({**ARCHESTRA, **fields}, user_id="alice", allow_shared=False)


def test_the_connection_key_is_needed_only_while_a_family_uses_it(
    app_and_service: tuple[FastAPI, ManagedConnections],  # noqa: F811
) -> None:
    _, service = app_and_service
    # Every family on a personal mode: no inference API key to store.
    keyless = service.create(
        {**KEYLESS, "access": EVERY_PERSONAL}, user_id="alice", allow_shared=False
    )
    assert keyless.api_key_masked is None and not keyless.needs_api_key
    secrets = service.secrets(keyless.id, user_id="alice")
    assert secrets is not None and secrets.api_key == ""
    # One family on the connection's key needs it, on create and on a later change.
    with pytest.raises(ManagedConnectionError, match="api_key"):
        service.create(
            {**KEYLESS, "access": {"claude": ACCESS_OWN_LOGIN}},
            user_id="alice",
            allow_shared=False,
        )
    with pytest.raises(ManagedConnectionError, match="Codex use the connection's key"):
        service.update(
            keyless.id,
            {"access": {"claude": ACCESS_PERSONAL_KEY, "copilot": ACCESS_PERSONAL_KEY}},
            user_id="alice",
            is_admin=False,
        )
    with_key = service.update(
        keyless.id,
        {"access": {"claude": ACCESS_PERSONAL_KEY}, "api_key": KEY},
        user_id="alice",
        is_admin=False,
    )
    assert with_key is not None and with_key.api_key_masked == "****cdef"
    # Moving a keyless connection to another gateway needs no key either.
    moved = service.update(
        with_key.id,
        {"access": EVERY_PERSONAL, "gateway_url": "https://other.example.com"},
        user_id="alice",
        is_admin=False,
    )
    assert moved is not None and moved.api_key_masked is None


def test_own_login_and_stored_connections_map_onto_access(
    app_and_service: tuple[FastAPI, ManagedConnections],  # noqa: F811
) -> None:
    _, service = app_and_service
    created = service.create(
        {**ARCHESTRA, "access": {"codex": ACCESS_OWN_LOGIN, "copilot": ACCESS_PERSONAL_KEY}},
        user_id="alice",
        allow_shared=False,
    )
    # A client from before ``access`` replaces only the own-login families.
    updated = service.update(
        created.id, {"own_login": ["claude"]}, user_id="alice", is_admin=False
    )
    assert updated is not None
    assert updated.to_response()["access"] == {
        "claude": ACCESS_OWN_LOGIN,
        "codex": ACCESS_CONNECTION_KEY,
        "copilot": ACCESS_PERSONAL_KEY,
    }
    # A connection stored before ``access`` has only the list.
    row = service._store.get("alice", STORE_PROVIDER, account_id=created.id, with_secret=True)
    assert row is not None
    metadata = {k: v for k, v in row.metadata.items() if k != "access"}
    service._store.upsert(
        "alice",
        STORE_PROVIDER,
        secret=row.secret,
        metadata={**metadata, "own_login": ["claude", "codex"]},
        account_id=created.id,
    )
    stored = service.get(created.id, user_id="alice")
    assert stored is not None and stored.own_login == ("claude", "codex")
    assert stored.access_for("copilot") == ACCESS_CONNECTION_KEY


def test_a_stored_subscription_connection_reports_claude_on_own_login(
    app_and_service: tuple[FastAPI, ManagedConnections],  # noqa: F811
) -> None:
    _, service = app_and_service
    created = service.create(
        {**ARCHESTRA, "auth_mode": AUTH_SUBSCRIPTION}, user_id="alice", allow_shared=False
    )
    body = created.to_response()
    assert body["access"] == {"claude": ACCESS_OWN_LOGIN}
    assert (body["own_login"], body["api_key_kind"]) == ([], "passthrough")
    # A client that sends the reported access back changes nothing.
    same = service.update(
        created.id, {"name": "Mine", "access": body["access"]}, user_id="alice", is_admin=False
    )
    assert same is not None and same.subscription and same.name == "Mine"
    # Leaving the stored form takes the new auth mode with the access.
    moved = service.update(
        created.id,
        {"auth_mode": AUTH_VIRTUAL_KEY, "access": {"claude": ACCESS_PERSONAL_KEY}},
        user_id="alice",
        is_admin=False,
    )
    assert moved is not None and not moved.subscription
    assert moved.access_for("claude") == ACCESS_PERSONAL_KEY


# -- each person's keys ---------------------------------------------------------------


def test_keys_are_stored_per_gateway_family_and_kind_and_masked(
    app_and_service: tuple[FastAPI, ManagedConnections],  # noqa: F811
) -> None:
    _, service = app_and_service
    keys = service.person_keys
    _personal(service, "alice", "claude", ALICE_CHAT)
    _personal(service, "alice", "copilot", ALICE_COPILOT)
    keys.set(
        {
            "gateway_url": GATEWAY,
            "key": ALICE_PASS,
            "kind": KEY_KIND_PASSTHROUGH,
            "family": "codex",
        },
        user_id="alice",
    )
    listed = keys.list(user_id="alice")
    assert [(k.kind, k.family, k.key_masked) for k in listed] == [
        (KEY_KIND_PASSTHROUGH, "codex", "****cdef"),
        (KEY_KIND_PERSONAL, "claude", "****cdef"),
        (KEY_KIND_PERSONAL, "copilot", "****abcd"),
    ]
    assert len({k.id for k in listed}) == 3
    assert ALICE_CHAT not in repr(listed) and ALICE_PASS not in repr(listed)
    rows = service._store.list_all(provider=KEYS_PROVIDER)
    assert all(not row.secret for row in rows)

    def chat(family: str, user: str = "alice") -> str | None:
        return keys.key_for(GATEWAY, user_id=user, kind=KEY_KIND_PERSONAL, family=family)

    assert (chat("claude"), chat("copilot"), chat("codex")) == (ALICE_CHAT, ALICE_COPILOT, None)
    # One kind never answers for the other, and one person never for another.
    assert keys.key_for(GATEWAY, user_id="alice", family="claude") is None
    assert chat("claude", "bob") is None and keys.list(user_id="bob") == []
    assert keys.delete(listed[1].id, user_id="bob") is None
    assert chat("claude") == ALICE_CHAT


def test_a_gateway_wide_passthrough_key_serves_a_family_until_it_has_its_own(
    app_and_service: tuple[FastAPI, ManagedConnections],  # noqa: F811
) -> None:
    _, service = app_and_service
    keys = service.person_keys
    # The form stored before per-harness keys: no kind, no family.
    service._store.upsert(
        "alice",
        KEYS_PROVIDER,
        secret={"key": ALICE_PASS},
        metadata={"gateway_origin": GATEWAY},
        account_id=person_key_id(GATEWAY),
    )
    wide = keys.list(user_id="alice")[0]
    assert (wide.kind, wide.family) == (KEY_KIND_PASSTHROUGH, None)
    for family in ("claude", "codex"):
        assert keys.key_for(GATEWAY, user_id="alice", family=family) == ALICE_PASS
    own = "pk-alice-codex-1234567890"
    keys.set(
        {"gateway_url": GATEWAY, "key": own, "kind": KEY_KIND_PASSTHROUGH, "family": "codex"},
        user_id="alice",
    )
    assert keys.key_for(GATEWAY, user_id="alice", family="codex") == own
    assert keys.key_for(GATEWAY, user_id="alice", family="claude") == ALICE_PASS
    # It never stands in for a personal chat key.
    assert keys.key_for(GATEWAY, user_id="alice", kind=KEY_KIND_PERSONAL, family="claude") is None


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({"kind": KEY_KIND_PERSONAL}, "needs the harness family"),
        ({"kind": KEY_KIND_PASSTHROUGH, "family": "copilot"}, "Copilot cannot use own login"),
        ({"kind": "bearer", "family": "claude"}, "kind must be"),
        ({"kind": KEY_KIND_PERSONAL, "family": "gemini"}, "family must be"),
    ],
)
def test_a_key_of_a_kind_no_family_can_use_is_refused(
    app_and_service: tuple[FastAPI, ManagedConnections],  # noqa: F811
    fields: dict[str, str],
    message: str,
) -> None:
    with pytest.raises(ManagedConnectionError, match=message):
        app_and_service[1].person_keys.set(
            {"gateway_url": GATEWAY, "key": ALICE_CHAT, **fields}, user_id="alice"
        )


async def test_the_key_routes_serve_only_the_callers_own_keys(
    app_and_service: tuple[FastAPI, ManagedConnections],  # noqa: F811
) -> None:
    app, _ = app_and_service
    body = {"gateway_url": GATEWAY, "key": ALICE_CHAT, "kind": KEY_KIND_PERSONAL}
    async with _as(app, "alice") as alice, _as(app, "bob") as bob:
        saved = await alice.put(KEYS_URL, json={**body, "family": "copilot"})
        assert saved.status_code == 200, saved.text
        assert (saved.json()["family"], saved.json()["key"]) == ("copilot", "****cdef")
        wide = await alice.put(LEGACY_KEYS_URL, json={"gateway_url": GATEWAY, "key": ALICE_PASS})
        listed = (await alice.get(KEYS_URL)).json()["data"]
        assert {(k["kind"], k["family"]) for k in listed} == {
            (KEY_KIND_PERSONAL, "copilot"),
            (KEY_KIND_PASSTHROUGH, None),
        }
        # The older path lists only the gateway-wide passthrough keys it can store.
        legacy = (await alice.get(LEGACY_KEYS_URL)).json()["data"]
        assert [k["id"] for k in legacy] == [wide.json()["id"]]
        assert ALICE_CHAT not in saved.text + repr(listed)
        assert (await bob.get(KEYS_URL)).json()["data"] == []
        assert (await bob.delete(f"{KEYS_URL}/{saved.json()['id']}")).status_code == 404
        assert (await alice.put(KEYS_URL, json=body)).status_code == 400
        assert (await alice.delete(f"{KEYS_URL}/{saved.json()['id']}")).json()["deleted"] is True
    for method in ("GET", "PUT", "DELETE"):
        assert not connections_scope_allows(method, KEYS_URL)
        assert not connections_scope_allows(method, f"{KEYS_URL}/abc")


# -- the session credential reply -------------------------------------------------------


async def test_a_personal_key_family_gets_its_owners_key_as_the_inference_key(
    app_and_service: tuple[FastAPI, ManagedConnections],  # noqa: F811
    db_uri: str,
) -> None:
    app, service = app_and_service
    # The connection has a key of its own, which only Codex uses.
    connection = await _shared(
        app, access={"claude": ACCESS_PERSONAL_KEY, "copilot": ACCESS_PERSONAL_KEY}
    )
    _personal(service, "alice", "claude", ALICE_CHAT)
    _personal(service, "alice", "copilot", ALICE_COPILOT)
    _personal(service, "bob", "claude", BOB_CHAT)
    project = await _project(app, "alice", connection)
    replies = {}
    for family in HARNESS_FAMILIES:
        session = _session(
            service,
            db_uri,
            owner="alice",
            project_id=project,
            connection_id=connection,
            family=family,
        )
        replies[family] = await _ask(service, "alice", connection, session)
    # Each family's own key, delivered exactly like a connection key.
    assert (replies["claude"]["api_key"], replies["claude"]["auth_mode"]) == (
        ALICE_CHAT,
        AUTH_VIRTUAL_KEY,
    )
    assert (replies["copilot"]["api_key"], replies["copilot"]["auth_mode"]) == (
        ALICE_COPILOT,
        AUTH_VIRTUAL_KEY,
    )
    assert replies["codex"]["api_key"] == KEY
    assert BOB_CHAT not in repr(replies)


async def test_a_missing_personal_key_is_refused_and_no_other_key_is_given(
    app_and_service: tuple[FastAPI, ManagedConnections],  # noqa: F811
    db_uri: str,
) -> None:
    app, service = app_and_service
    connection = await _shared(app, access=EVERY_PERSONAL)
    # Bob has every key; Alice has only a passthrough key and another family's chat key.
    for family in HARNESS_FAMILIES:
        _personal(service, "bob", family, BOB_CHAT)
    _personal(service, "alice", "codex", ALICE_CHAT)
    service.person_keys.set({"gateway_url": GATEWAY, "key": ALICE_PASS}, user_id="alice")
    project = await _project(app, "alice", connection)
    for family in ("claude", "copilot"):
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
            "problem": PERSONAL_KEY_MISSING,
            "family": family,
            "gateway_origin": GATEWAY,
        }


async def test_own_login_takes_the_familys_own_passthrough_key(
    app_and_service: tuple[FastAPI, ManagedConnections],  # noqa: F811
    db_uri: str,
) -> None:
    app, service = app_and_service
    connection = await _shared(app, access={"claude": ACCESS_OWN_LOGIN, "codex": ACCESS_OWN_LOGIN})
    service.person_keys.set(
        {
            "gateway_url": GATEWAY,
            "key": ALICE_PASS,
            "kind": KEY_KIND_PASSTHROUGH,
            "family": "codex",
        },
        user_id="alice",
    )
    # A personal chat key is not a passthrough key.
    _personal(service, "alice", "claude", ALICE_CHAT)
    project = await _project(app, "alice", connection)
    sessions = {
        family: _session(
            service,
            db_uri,
            owner="alice",
            project_id=project,
            connection_id=connection,
            family=family,
        )
        for family in ("claude", "codex")
    }
    codex = await _ask(service, "alice", connection, sessions["codex"])
    claude = await _ask(service, "alice", connection, sessions["claude"])
    assert (codex["api_key"], codex["auth_mode"]) == (ALICE_PASS, AUTH_SUBSCRIPTION)
    assert claude["problem"] == PASSTHROUGH_KEY_MISSING and "api_key" not in claude


# -- runner delivery -----------------------------------------------------------------


@pytest.fixture()
def _routes() -> Any:
    yield
    harness_connection._routes.clear()


def _server(reply: dict[str, Any]) -> Any:
    """The broker fetch of a runner whose server answers *reply*."""
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _request: httpx.Response(200, json=reply))
    )
    return functools.partial(
        fetch_managed_connection,
        client=client,
        environ={"OMNIGENT_HOST_ID": "h1", "OMNIGENT_HOST_TOKEN": "t"},
    )


async def test_copilot_sdk_and_cli_run_on_the_owners_personal_chat_key(
    app_and_service: tuple[FastAPI, ManagedConnections],  # noqa: F811
    db_uri: str,
    _routes: None,
) -> None:
    app, service = app_and_service
    connection = await _shared(
        app,
        access={"copilot": ACCESS_PERSONAL_KEY},
        models=[{"id": "github-copilot:gpt-6-luna", "harnesses": ["copilot"], "default": True}],
    )
    _personal(service, "alice", "copilot", ALICE_COPILOT)
    project = await _project(app, "alice", connection)
    session = _session(
        service,
        db_uri,
        owner="alice",
        project_id=project,
        connection_id=connection,
        family="copilot",
    )
    reply = await _ask(service, "alice", connection, session)
    harness_connection.note_session_labels(
        "s1",
        {PROJECT_CONNECTION_LABEL_KEY: "copilot", MANAGED_CONNECTION_LABEL_KEY: connection},
    )
    await harness_connection.prepare_session(
        "s1",
        fetch=_server({"connected": True, **reply}),
        environ={"RUNNER_SERVER_URL": "http://server.example.com"},
    )
    # The Copilot SDK ("copilot") and the Copilot CLI agent ("acp") get the same provider.
    for harness in ("copilot", "acp"):
        env = harness_connection.harness_env("s1", harness)
        provider = provider_from_env(env)
        assert provider is not None and provider.model(None) == "github-copilot:gpt-6-luna"
        assert env[KEY_ENV] == ALICE_COPILOT and KEY not in repr(env)


@pytest.mark.parametrize(
    ("problem", "wording"),
    [
        (PASSTHROUGH_KEY_MISSING, "uses your own login, and you have no passthrough key"),
        (PERSONAL_KEY_MISSING, "uses your personal chat key, and you have no personal chat key"),
    ],
)
@pytest.mark.parametrize(
    ("family", "harness", "label"),
    [
        ("claude", "claude-sdk", "Claude"),
        ("codex", "codex", "Codex"),
        ("copilot", "copilot", "Copilot"),
        ("copilot", "acp", "Copilot"),
    ],
)
async def test_a_refusal_reaches_the_session_for_every_harness_and_mode(
    _routes: None, problem: str, wording: str, family: str, harness: str, label: str
) -> None:
    from omnigent.runner.native import orchestration as native

    reply = {"connected": False, "problem": problem, "family": family, "gateway_origin": GATEWAY}
    fetch = _server(reply)
    with pytest.raises(ProjectConnectionError) as refused:
        await fetch("c1", session_id="s1", server_url="http://server.example.com")
    message = refused.value.message
    assert message.startswith(f"{label} on this project's connection {wording} for {GATEWAY}.")
    assert "Settings > Connections > Your keys" in message
    assert "not started on the connection's key" in message
    # A native launch: the start failure carries the refusal, not a pointer to the runner log.
    payload = native._native_terminal_start_error_payload(refused.value, label, session_id="s1")
    assert payload["message"] == f"{message} Error ID: {payload['error_id']}."
    other = native._native_terminal_start_error_payload(RuntimeError("x"), label, session_id="s1")
    assert "see the runner log" in other["message"]
    # An SDK launch: the spawn is refused with the same message, which the runner publishes.
    harness_connection.note_session_labels(
        "s1", {PROJECT_CONNECTION_LABEL_KEY: family, MANAGED_CONNECTION_LABEL_KEY: "c1"}
    )
    await harness_connection.prepare_session(
        "s1", fetch=fetch, environ={"RUNNER_SERVER_URL": "http://server.example.com"}
    )
    with pytest.raises(ProjectConnectionError) as spawn:
        harness_connection.harness_env("s1", harness)
    assert spawn.value.message == message


async def test_a_failed_native_start_stays_on_the_session_as_last_task_error(
    app_and_service: tuple[FastAPI, ManagedConnections],  # noqa: F811
) -> None:
    _, service = app_and_service
    store = service.session_store
    assert store is not None
    conversation = store.create_conversation(workspace="/work", runner_id="runner-1")
    error = SimpleNamespace(
        code="native_terminal_start_failed",
        message="Claude on this project's connection uses your own login, and you have no key.",
    )
    seen: list[dict[str, str] | None] = []

    async def original(session_id: str, *_args: object, **_kwargs: object) -> str:
        # The labels are already stored when the failed status goes out.
        seen.append(_last_task_error_from_labels(store.get_conversation(session_id).labels))
        return "item-1"

    from omnigent._fork.project_connection_refusal import wrap_persist_native_terminal_failure

    persist = wrap_persist_native_terminal_failure(original, orchestration)
    item_id = await persist(
        conversation.id, conversation, None, store, error, None, created_by="alice"
    )
    assert item_id == "item-1"
    last = _last_task_error_from_labels(store.get_conversation(conversation.id).labels)
    assert last is not None and seen == [last]
    assert (last["code"], last["message"]) == (error.code, error.message)
    # The server's ensure path runs the wrapper.
    assert hasattr(orchestration._persist_native_terminal_failure, "__wrapped__")


# -- the sweep -------------------------------------------------------------------------


async def test_a_key_change_restarts_only_the_sessions_that_send_that_key(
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
    connection = await _shared(
        app,
        access={"claude": ACCESS_OWN_LOGIN, "codex": ACCESS_OWN_LOGIN, "copilot": "personal_key"},
    )
    sessions: dict[tuple[str, str], str] = {}
    for user in ("alice", "bob"):
        project = await _project(app, user, connection)
        for family in HARNESS_FAMILIES:
            sessions[user, family] = _session(
                service,
                db_uri,
                owner=user,
                project_id=project,
                connection_id=connection,
                family=family,
            )

    def restarted() -> list[str]:
        done = sorted(ended)
        ended.clear()
        return done

    async with _as(app, "alice") as alice:
        chat = {"gateway_url": GATEWAY, "key": ALICE_COPILOT, "kind": KEY_KIND_PERSONAL}
        saved = await alice.put(KEYS_URL, json={**chat, "family": "copilot"})
        assert saved.json()["sessions"]["restarted"] == 1
        assert restarted() == [sessions["alice", "copilot"]]
        # A chat key for a family on another mode is sent by no session.
        other = await alice.put(KEYS_URL, json={**chat, "family": "claude"})
        assert other.json()["sessions"]["affected"] == 0 and restarted() == []
        # A gateway-wide passthrough key reaches both own-login families.
        wide = await alice.put(KEYS_URL, json={"gateway_url": GATEWAY, "key": ALICE_PASS})
        assert restarted() == sorted([sessions["alice", "claude"], sessions["alice", "codex"]])
        own = await alice.put(
            KEYS_URL,
            json={
                "gateway_url": GATEWAY,
                "key": "pk-alice-codex-1234567890",
                "kind": KEY_KIND_PASSTHROUGH,
                "family": "codex",
            },
        )
        assert own.json()["sessions"]["restarted"] == 1
        assert restarted() == [sessions["alice", "codex"]]
        # Codex now has its own key, so the gateway-wide one is only Claude's.
        await alice.delete(f"{KEYS_URL}/{wide.json()['id']}")
        assert restarted() == [sessions["alice", "claude"]]
        removed = await alice.delete(f"{KEYS_URL}/{saved.json()['id']}")
        assert removed.json()["sessions"]["restarted"] == 1
        assert restarted() == [sessions["alice", "copilot"]]


# -- models follow the access -------------------------------------------------------------


class _Gateway:
    """An Archestra model router that lists different models for different keys."""

    def __init__(self, listings: dict[str, list[str]]) -> None:
        self.listings = listings
        self.bearers: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        bearer = request.headers.get("authorization", "").removeprefix("Bearer ")
        self.bearers.append(bearer)
        if bearer not in self.listings:
            return httpx.Response(401, json={"error": "unknown key"})
        if request.url.path.endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": i} for i in self.listings[bearer]]})
        return httpx.Response(200, json={"output_text": "OK"})


def _with_gateway(service: ManagedConnections, listings: dict[str, list[str]]) -> _Gateway:
    gateway = _Gateway(listings)
    service.gateway_transport = httpx.MockTransport(gateway)
    service.gateway_policy = GatewayPolicy(frozenset({("https", "gateway.example.com", 443)}))
    return gateway


def test_discovery_lists_each_family_with_the_key_its_sessions_send(
    app_and_service: tuple[FastAPI, ManagedConnections],  # noqa: F811
) -> None:
    _, service = app_and_service
    gateway = _with_gateway(
        service,
        {
            KEY: ["openai:gpt-6-luna", "anthropic:claude-haiku-5-5"],
            ALICE_COPILOT: ["github-copilot:gpt-6-terra"],
        },
    )
    by_hand = {"id": "claude-opus-5", "harnesses": ["claude"]}
    created = service.create(
        {
            **ARCHESTRA,
            "models": [by_hand],
            "access": {"claude": ACCESS_OWN_LOGIN, "copilot": ACCESS_PERSONAL_KEY},
        },
        user_id="alice",
        allow_shared=False,
    )
    # No key of Alice's yet: only Codex, on the connection's key, is listed.
    first = service.discover(created.id, user_id="alice")
    assert first is not None
    sources = {s["family"]: s for s in first["sources"]}
    assert (sources["codex"]["status"], sources["codex"]["key"]) == ("ok", "connection")
    assert (sources["claude"]["status"], sources["claude"]["key"]) == ("own_login", None)
    assert (sources["copilot"]["status"], sources["copilot"]["key"]) == ("key_missing", "personal")
    assert "Your keys" in sources["copilot"]["message"]
    offered = {m["id"]: m["harnesses"] for m in first["models"]}
    # The connection key's Claude model is not offered to Claude, which runs on own login.
    assert offered == {"openai:gpt-6-luna": ["codex"], "anthropic:claude-haiku-5-5": []}
    # A model added by hand for an unlisted family is not reported as gone.
    assert first["unlisted"] == [] and set(first["suggested_defaults"]) == {"codex"}

    _personal(service, "alice", "copilot", ALICE_COPILOT)
    second = service.discover(created.id, user_id="alice")
    assert second is not None
    offered = {m["id"]: m["harnesses"] for m in second["models"]}
    assert offered["github-copilot:gpt-6-terra"] == ["copilot"]
    # Copilot's listing came from Alice's key only; the connection's models stay Codex's.
    assert offered["openai:gpt-6-luna"] == ["codex"]
    copilot = next(s for s in second["sources"] if s["family"] == "copilot")
    assert (copilot["status"], copilot["key"]) == ("ok", "personal")
    assert set(gateway.bearers) == {KEY, ALICE_COPILOT}
    assert ALICE_COPILOT not in repr(second) and KEY not in repr(second)


def test_a_keyless_connection_lists_nothing_until_the_person_has_a_key(
    app_and_service: tuple[FastAPI, ManagedConnections],  # noqa: F811
) -> None:
    _, service = app_and_service
    gateway = _with_gateway(service, {ALICE_CHAT: ["anthropic:claude-haiku-5-5"]})
    created = service.create(
        {**KEYLESS, "access": EVERY_PERSONAL}, user_id="alice", allow_shared=False
    )
    # No automatic pick either: one person's key must not choose a connection's models.
    filled = service.fill_auto_models(created.id, user_id="alice")
    assert filled is not None and filled.models == () and filled.auto_models is None
    empty = service.discover(created.id, user_id="alice")
    assert empty is not None and empty["models"] == [] and gateway.bearers == []
    assert {s["status"] for s in empty["sources"]} == {"key_missing"}
    _personal(service, "alice", "claude", ALICE_CHAT)
    found = service.discover(created.id, user_id="alice")
    assert found is not None
    assert [(m["id"], m["harnesses"]) for m in found["models"]] == [
        ("anthropic:claude-haiku-5-5", ["claude"])
    ]


def test_a_model_test_uses_the_key_of_the_family_it_tests(
    app_and_service: tuple[FastAPI, ManagedConnections],  # noqa: F811
) -> None:
    _, service = app_and_service
    gateway = _with_gateway(service, {KEY: [], ALICE_COPILOT: []})
    created = service.create(
        {**ARCHESTRA, "access": {"claude": ACCESS_OWN_LOGIN, "copilot": ACCESS_PERSONAL_KEY}},
        user_id="alice",
        allow_shared=False,
    )

    def run(family: str | None) -> dict[str, Any] | None:
        return service.run_model_test(
            created.id, "openai:gpt-6-luna", "responses", user_id="alice", family=family
        )

    codex = run("codex")
    assert codex is not None and (codex["ok"], codex["key"]) == (True, "connection")
    plain = run(None)
    assert plain is not None and plain["key"] == "connection"
    with pytest.raises(ManagedConnectionError, match="cannot be tested from the server"):
        run("claude")
    with pytest.raises(ManagedConnectionError, match="you have none"):
        run("copilot")
    _personal(service, "alice", "copilot", ALICE_COPILOT)
    copilot = run("copilot")
    assert copilot is not None and (copilot["ok"], copilot["key"]) == (True, "personal")
    assert gateway.bearers == [KEY, KEY, ALICE_COPILOT]
