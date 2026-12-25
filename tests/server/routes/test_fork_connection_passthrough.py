"""A connection's passthrough families and passthrough key, next to its inference API key."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import httpx
import pytest
from fastapi import FastAPI

from omnigent._fork import project_connection_refusal
from omnigent.gateway_discovery import GatewayPolicy
from omnigent.gateway_models import (
    AUTH_SUBSCRIPTION,
    AUTH_VIRTUAL_KEY,
    CONNECTION_KEY_MISSING,
    HARNESS_FAMILIES,
    PASSTHROUGH_KEY_MISSING,
    passthrough_capable_families,
)
from omnigent.managed_connections import (
    STORE_PROVIDER,
    ManagedConnection,
    ManagedConnectionError,
    ManagedConnections,
    copilot_base_url,
    without_auth_mode,
)
from omnigent.project_connections import (
    MANAGED_CONNECTION_LABEL_KEY,
    PROJECT_CONNECTION_LABEL_KEY,
    PROJECT_CONNECTION_NOTE_LABEL_KEY,
)
from omnigent.server.managed_connection_broker import resolve_managed_connection
from omnigent.server.routes import sessions as sessions_facade
from omnigent.server.routes._sessions import orchestration
from omnigent.server.routes._sessions.helpers import _last_task_error_from_labels
from omnigent.server.routes.managed_connections import families_to_restart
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
PASS = "pk-alice-1234567890abcdef"
ARCHESTRA = {**BODY, "backend": "archestra"}
# Copilot on a passthrough key needs a listed model; the server cannot discover them.
COPILOT_MODEL = {"id": "gpt-6-luna", "harnesses": ["copilot"]}
SPLIT = {
    **ARCHESTRA,
    "passthrough_families": ["claude", "codex"],
    "passthrough_key": PASS,
    "models": [COPILOT_MODEL],
}
URL = "/v1/managed-connections"


def _create(service: ManagedConnections, **fields: Any) -> ManagedConnection:
    body = {k: v for k, v in {**SPLIT, **fields}.items() if v is not None}
    return service.create(body, user_id="alice", allow_shared=True)


def _session(
    service: ManagedConnections,
    db_uri: str,
    *,
    project_id: str | None,
    connection_id: str,
    family: str,
) -> str:
    """An idle session of alice, routed for *family* through the connection."""
    assert service.session_store is not None
    HostStore(db_uri).upsert_on_connect(HOST, "host", "alice")
    conversation = service.session_store.create_conversation(
        host_id=HOST,
        workspace="/work",
        project_id=project_id,
        runner_id="runner-1",
        labels={
            PROJECT_CONNECTION_LABEL_KEY: f"{family}+isolated",
            MANAGED_CONNECTION_LABEL_KEY: connection_id,
        },
    )
    service.session_store.set_session_live_status(conversation.id, "idle")
    SqlAlchemyPermissionStore(db_uri).grant("alice", conversation.id, 4)
    return conversation.id


async def _project(
    app: FastAPI, connection_id: str, families: tuple[str, ...] = HARNESS_FAMILIES
) -> str:
    managed = {"source": "managed", "connection_id": connection_id}
    async with _as(app, "alice") as client:
        created = await client.post(
            "/v1/projects",
            json={
                "name": "p",
                "config": {"connections": dict.fromkeys(families, managed)},
            },
        )
    assert created.status_code == 200, created.text
    return created.json()["id"]


async def _sessions(
    app: FastAPI, service: ManagedConnections, db_uri: str, connection_id: str
) -> dict[str, str]:
    """One idle session per harness family, in a project that binds the connection."""
    project = await _project(app, connection_id)
    return {
        family: _session(
            service, db_uri, project_id=project, connection_id=connection_id, family=family
        )
        for family in HARNESS_FAMILIES
    }


async def _ask(service: ManagedConnections, connection_id: str, session_id: str):
    return await resolve_managed_connection(
        "alice", store=service, connection_id=connection_id, session_id=session_id, host_id=HOST
    )


# -- validation -----------------------------------------------------------------


def test_passthrough_is_offered_on_personal_archestra_connections_only() -> None:
    assert passthrough_capable_families("archestra", shared=False) == HARNESS_FAMILIES
    assert passthrough_capable_families("archestra", shared=True) == ()
    assert passthrough_capable_families("litellm", shared=False) == ()
    assert passthrough_capable_families("generic", shared=False) == ()


def test_passthrough_families_are_stored_in_family_order_with_the_keys_masked(
    app_and_service: tuple[FastAPI, ManagedConnections],  # noqa: F811
) -> None:
    _, service = app_and_service
    created = _create(service, passthrough_families=["copilot", "claude"])
    assert created.passthrough_families == ("claude", "copilot")
    assert created.inference_families == ("codex",)
    body = created.to_response()
    assert body["passthrough_families"] == ["claude", "copilot"]
    assert body["passthrough_key"] == "****cdef" and body["api_key"] == "****cdef"
    assert PASS not in repr(body) and KEY not in repr(body)
    assert not {"access", "own_login", "api_key_kind"} & set(body)
    listed = service.list(user_id="alice")[0].to_response()
    assert listed == service.get(created.id, user_id="alice").to_response() == body  # type: ignore[union-attr]


@pytest.mark.parametrize(
    ("fields", "reason"),
    [
        ({"shared": True}, "shared connection cannot use a passthrough key"),
        ({"backend": "litellm"}, "needs an Archestra gateway"),
        ({"backend": "generic"}, "needs an Archestra gateway"),
        ({"harnesses": ["claude"]}, "codex, which is not one of the connection's harnesses"),
        ({"passthrough_families": ["gemini"]}, "passthrough_families must be a list"),
        ({"passthrough_families": "claude"}, "passthrough_families must be a list"),
        ({"passthrough_key": None}, "passthrough_key is required: Claude, Codex"),
        ({"api_key": None}, "api_key is required: Copilot"),
        ({"passthrough_key": "has space"}, "passthrough_key must be a single-line string"),
    ],
)
def test_passthrough_that_cannot_work_is_refused(
    app_and_service: tuple[FastAPI, ManagedConnections],  # noqa: F811
    fields: dict[str, Any],
    reason: str,
) -> None:
    _, service = app_and_service
    with pytest.raises(ManagedConnectionError, match=reason):
        _create(service, **fields)


def test_each_key_is_required_only_while_a_harness_sends_it(
    app_and_service: tuple[FastAPI, ManagedConnections],  # noqa: F811
) -> None:
    _, service = app_and_service
    # Every harness on passthrough: no inference API key is needed.
    every = _create(service, passthrough_families=list(HARNESS_FAMILIES), api_key=None)
    assert every.api_key_masked is None and every.inference_families == ()
    # No harness on passthrough: no passthrough key is needed.
    none = _create(service, passthrough_families=[], passthrough_key=None)
    assert none.passthrough_key_masked is None

    def update(connection: ManagedConnection, **body: Any) -> ManagedConnection | None:
        return service.update(connection.id, body, user_id="alice", is_admin=False)

    with pytest.raises(ManagedConnectionError, match="api_key is required: Copilot"):
        update(every, passthrough_families=["claude", "codex"])
    with pytest.raises(ManagedConnectionError, match="passthrough_key is required: Claude"):
        update(none, passthrough_families=["claude"])
    with pytest.raises(ManagedConnectionError, match="passthrough_key is required"):
        update(_create(service), passthrough_key=None)
    with pytest.raises(ManagedConnectionError, match="needs an Archestra gateway"):
        update(_create(service), backend="litellm")


def test_unselecting_a_harness_removes_it_from_passthrough_and_keeps_the_stored_keys(
    app_and_service: tuple[FastAPI, ManagedConnections],  # noqa: F811
) -> None:
    _, service = app_and_service
    created = _create(service)
    updated = service.update(
        created.id, {"harnesses": ["codex", "copilot"]}, user_id="alice", is_admin=False
    )
    assert updated is not None and updated.passthrough_families == ("codex",)
    # No harness on passthrough any more: the key stays stored, and is sent by none.
    plain = service.update(
        created.id, {"passthrough_families": []}, user_id="alice", is_admin=False
    )
    assert plain is not None and plain.passthrough_families == ()
    assert plain.passthrough_key_masked == "****cdef"
    secrets = service.secrets(created.id, user_id="alice")
    assert secrets is not None and secrets.passthrough_key == PASS
    assert [secrets.family_key(f).key for f in ("codex", "copilot")] == [KEY, KEY]
    # ``null`` removes a key no harness sends.
    removed = service.update(
        created.id, {"passthrough_key": None}, user_id="alice", is_admin=False
    )
    assert removed is not None and removed.passthrough_key_masked is None


def test_a_gateway_change_drops_both_keys_of_the_old_gateway(
    app_and_service: tuple[FastAPI, ManagedConnections],  # noqa: F811
) -> None:
    _, service = app_and_service
    created = _create(service)
    other = {"gateway_url": "https://other.example.com"}
    with pytest.raises(ManagedConnectionError, match="passthrough_key is required"):
        service.update(created.id, {**other, "api_key": KEY}, user_id="alice", is_admin=False)
    moved = service.update(
        created.id,
        {
            **other,
            "api_key": "sk-new-1234567890abcdef",
            "passthrough_key": "pk-new-1234567890abcd",
        },
        user_id="alice",
        is_admin=False,
    )
    assert moved is not None and moved.passthrough_key_masked == "****abcd"


def test_the_copilot_proxy_url_keeps_the_profile_of_the_route() -> None:
    profile = "0f8fad5b-d9cb-469f-a165-70867728950e"
    assert copilot_base_url("archestra", GATEWAY, "") == f"{GATEWAY}/v1/github-copilot"
    assert (
        copilot_base_url("archestra", GATEWAY, f"/v1/model-router/{profile}")
        == f"{GATEWAY}/v1/github-copilot/{profile}"
    )
    assert copilot_base_url("litellm", GATEWAY, "") == ""


# -- the credential reply ---------------------------------------------------------


async def test_each_family_gets_its_own_key_and_never_the_other(
    app_and_service: tuple[FastAPI, ManagedConnections],  # noqa: F811
    db_uri: str,
) -> None:
    app, service = app_and_service
    created = _create(service)
    sessions = await _sessions(app, service, db_uri, created.id)
    replies = {f: await _ask(service, created.id, sessions[f]) for f in HARNESS_FAMILIES}
    for family in ("claude", "codex"):
        assert replies[family]["api_key"] == PASS
        assert replies[family]["auth_mode"] == AUTH_SUBSCRIPTION
        assert KEY not in repr(replies[family])
    assert replies["copilot"]["api_key"] == KEY
    assert replies["copilot"]["auth_mode"] == AUTH_VIRTUAL_KEY
    assert PASS not in repr(replies["copilot"])
    assert replies["claude"]["anthropic_base_url"] == f"{GATEWAY}/v1/anthropic"
    assert replies["codex"]["openai_base_url"] == f"{GATEWAY}/v1/openai"
    assert replies["copilot"]["copilot_base_url"] == f"{GATEWAY}/v1/github-copilot"


async def test_copilot_on_passthrough_gets_the_passthrough_key_and_the_copilot_proxy(
    app_and_service: tuple[FastAPI, ManagedConnections],  # noqa: F811
    db_uri: str,
) -> None:
    app, service = app_and_service
    created = _create(service, passthrough_families=["copilot"])
    sessions = await _sessions(app, service, db_uri, created.id)
    reply = await _ask(service, created.id, sessions["copilot"])
    assert (reply["api_key"], reply["auth_mode"]) == (PASS, AUTH_SUBSCRIPTION)
    assert reply["copilot_base_url"] == f"{GATEWAY}/v1/github-copilot"
    assert (await _ask(service, created.id, sessions["claude"]))["api_key"] == KEY


async def test_a_family_whose_key_is_not_stored_is_refused_without_the_other_key(
    app_and_service: tuple[FastAPI, ManagedConnections],  # noqa: F811
    db_uri: str,
) -> None:
    app, service = app_and_service
    created = _create(service)
    sessions = await _sessions(app, service, db_uri, created.id)
    # A row whose key was lost: the API never stores one.
    row = service._store.get("alice", STORE_PROVIDER, account_id=created.id)
    assert row is not None

    def store(secret: dict[str, str]) -> None:
        service._store.upsert(
            "alice", STORE_PROVIDER, secret=secret, metadata=row.metadata, account_id=created.id
        )

    store({"api_key": KEY})
    refused = await _ask(service, created.id, sessions["codex"])
    assert refused == {
        "connected": False,
        "problem": PASSTHROUGH_KEY_MISSING,
        "family": "codex",
        "enforced": True,
    }
    assert (await _ask(service, created.id, sessions["copilot"]))["api_key"] == KEY
    store({"passthrough_key": PASS})
    refused = await _ask(service, created.id, sessions["copilot"])
    assert refused == {
        "connected": False,
        "problem": CONNECTION_KEY_MISSING,
        "family": "copilot",
        "enforced": True,
    }
    assert (await _ask(service, created.id, sessions["claude"]))["api_key"] == PASS


# -- connections stored before passthrough_families (auth_mode) ---------------------


async def test_a_stored_subscription_connection_reads_as_claude_on_passthrough(
    app_and_service: tuple[FastAPI, ManagedConnections],  # noqa: F811
    db_uri: str,
) -> None:
    app, service = app_and_service
    # As the earlier release stored it: the passthrough key under ``api_key``.
    service._store.upsert(
        "alice",
        STORE_PROVIDER,
        secret={"api_key": PASS},
        metadata={
            "name": "Mine",
            "gateway_url": GATEWAY,
            "backend": "archestra",
            "route": "",
            "models": [],
            "harnesses": ["claude"],
            "auth_mode": "subscription_passthrough",
        },
        account_id="c" * 32,
    )
    found = service.get("c" * 32, user_id="alice")
    assert found is not None
    body = found.to_response()
    assert body["passthrough_families"] == ["claude"] and body["harnesses"] == ["claude"]
    assert body["passthrough_key"] == "****cdef" and body["api_key"] is None
    assert body["auth_mode"] == "subscription_passthrough"
    secrets = service.secrets("c" * 32, user_id="alice")
    assert secrets is not None and (secrets.passthrough_key, secrets.api_key) == (PASS, "")
    project = await _project(app, "c" * 32, ("claude",))
    session = _session(
        service, db_uri, project_id=project, connection_id="c" * 32, family="claude"
    )
    reply = await _ask(service, "c" * 32, session)
    assert (reply["api_key"], reply["auth_mode"]) == (PASS, AUTH_SUBSCRIPTION)
    # An edit stores it in the current form and keeps the key.
    renamed = service.update("c" * 32, {"name": "Renamed"}, user_id="alice", is_admin=False)
    assert renamed is not None and renamed.passthrough_families == ("claude",)
    row = service._store.get("alice", STORE_PROVIDER, account_id="c" * 32, with_secret=True)
    assert row is not None and row.secret == {"passthrough_key": PASS}
    assert "auth_mode" not in row.metadata and row.metadata["passthrough_families"] == ["claude"]


def test_a_request_with_auth_mode_is_read_as_the_current_fields() -> None:
    assert without_auth_mode({"auth_mode": "subscription_passthrough", "api_key": PASS}) == {
        "harnesses": ["claude"],
        "passthrough_families": ["claude"],
        "passthrough_key": PASS,
    }
    assert without_auth_mode({"auth_mode": "virtual_key", "api_key": KEY}) == {
        "passthrough_families": [],
        "api_key": KEY,
    }
    assert without_auth_mode({"name": "n"}) == {"name": "n"}
    with pytest.raises(ManagedConnectionError, match="auth_mode must be one of"):
        without_auth_mode({"auth_mode": "oauth"})
    with pytest.raises(ManagedConnectionError, match="Claude only"):
        without_auth_mode({"auth_mode": "subscription_passthrough", "harnesses": ["codex"]})


async def test_an_api_client_sending_auth_mode_keeps_working(
    app_and_service: tuple[FastAPI, ManagedConnections],  # noqa: F811
) -> None:
    app, service = app_and_service
    legacy = {k: v for k, v in ARCHESTRA.items() if k != "api_key"}
    async with _as(app, "alice") as alice:
        created = await alice.post(
            URL, json={**legacy, "api_key": PASS, "auth_mode": "subscription_passthrough"}
        )
        assert created.status_code == 200, created.text
        body = created.json()
        assert body["auth_mode"] == "subscription_passthrough"
        assert body["passthrough_families"] == ["claude"] and body["api_key"] is None
        # Its key update is the passthrough key's.
        rotated = await alice.patch(
            f"{URL}/{body['id']}",
            json={"auth_mode": "subscription_passthrough", "api_key": "pk-new-1234567890abcd"},
        )
        assert rotated.status_code == 200, rotated.text
        secrets = service.secrets(body["id"], user_id="alice")
        assert secrets is not None and secrets.passthrough_key == "pk-new-1234567890abcd"
        assert secrets.api_key == ""
        plain = await alice.post(URL, json={**ARCHESTRA, "auth_mode": "virtual_key"})
        assert plain.json()["passthrough_families"] == []
        assert plain.json()["auth_mode"] == "virtual_key"


# -- the sweep ----------------------------------------------------------------------


def test_a_key_change_names_only_the_families_that_send_that_key() -> None:
    before = SimpleNamespace(
        passthrough_families=("claude", "codex"), inference_families=("copilot",)
    )
    moved = SimpleNamespace(
        passthrough_families=("claude",), inference_families=("codex", "copilot")
    )
    assert families_to_restart(before, before, {"passthrough_key"}) == {"claude", "codex"}  # type: ignore[arg-type]
    assert families_to_restart(before, before, {"api_key"}) == {"copilot"}  # type: ignore[arg-type]
    assert families_to_restart(before, moved, {"passthrough_families"}) == {"codex"}  # type: ignore[arg-type]
    assert families_to_restart(before, before, {"models", "harnesses"}) == set()  # type: ignore[arg-type]
    for field in ("gateway_url", "backend", "route", "budget_key"):
        assert families_to_restart(before, before, {field, "api_key"}) is None  # type: ignore[arg-type]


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
    created = _create(service)
    sessions = await _sessions(app, service, db_uri, created.id)

    async def patch(body: dict[str, Any]) -> tuple[dict[str, int] | None, list[str]]:
        async with _as(app, "alice") as alice:
            response = await alice.patch(f"{URL}/{created.id}", json=body)
        assert response.status_code == 200, response.text
        done = sorted(ended)
        ended.clear()
        return response.json().get("sessions"), done

    counts, restarted = await patch({"passthrough_key": "pk-new-1234567890abcd"})
    assert restarted == sorted([sessions["claude"], sessions["codex"]])
    assert counts is not None and (counts["affected"], counts["restarted"]) == (2, 2)
    counts, restarted = await patch({"api_key": "sk-new-1234567890abcdef"})
    assert restarted == [sessions["copilot"]] and counts is not None and counts["restarted"] == 1
    # Codex moves to the inference API key: only its session holds a stale key.
    _, restarted = await patch({"passthrough_families": ["claude"]})
    assert restarted == [sessions["codex"]]
    # A save that changes no key and no family restarts nothing.
    counts, restarted = await patch({"name": "Renamed", "passthrough_families": ["claude"]})
    assert counts is None and restarted == []
    # Removing the last passthrough family and its key.
    _, restarted = await patch({"passthrough_families": [], "passthrough_key": None})
    assert restarted == [sessions["claude"]]
    counts, restarted = await patch({"route": "/v1/model-router/agent-1"})
    assert counts is not None and counts["restarted"] == 3 and len(restarted) == 3


# -- models and tests follow the split ----------------------------------------------


class _Gateway:
    """An Archestra model router that records the bearer of each call."""

    def __init__(self, models: list[str]) -> None:
        self.models = models
        self.bearers: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.bearers.append(request.headers.get("authorization", "").removeprefix("Bearer "))
        if request.url.path.endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": i} for i in self.models]})
        return httpx.Response(200, json={"output_text": "OK"})


def _with_gateway(service: ManagedConnections, models: list[str]) -> _Gateway:
    gateway = _Gateway(models)
    service.gateway_transport = httpx.MockTransport(gateway)
    service.gateway_policy = GatewayPolicy(frozenset({("https", "gateway.example.com", 443)}))
    return gateway


def test_discovery_and_tests_use_the_inference_key_for_the_families_on_it(
    app_and_service: tuple[FastAPI, ManagedConnections],  # noqa: F811
) -> None:
    _, service = app_and_service
    gateway = _with_gateway(service, ["openai:gpt-6-luna", "anthropic:claude-haiku-5-5"])
    by_hand = {"id": "claude-opus-5", "harnesses": ["claude"]}
    created = _create(service, models=[by_hand])
    found = service.discover(created.id, user_id="alice")
    assert found is not None
    # Claude and Codex keep their own login: no listed model is offered to them.
    assert {m["id"]: m["harnesses"] for m in found["models"]} == {
        "openai:gpt-6-luna": ["copilot"],
        "anthropic:claude-haiku-5-5": ["copilot"],
    }
    # A model listed by hand for a passthrough harness is not reported as gone.
    assert found["unlisted"] == [] and set(found["suggested_defaults"]) == {"copilot"}
    tested = service.run_model_test(created.id, "openai:gpt-6-luna", "responses", user_id="alice")
    assert tested is not None and tested["ok"] is True
    assert set(gateway.bearers) == {KEY}
    # The automatic pick fills only the harness on the inference API key.
    filled = service.fill_auto_models(created.id, user_id="alice")
    assert filled is not None and filled.auto_models is not None
    assert filled.auto_models["families"] == ["copilot"]
    assert PASS not in repr(found) and KEY not in repr(found)


def test_a_connection_with_every_harness_on_passthrough_is_not_listed_or_tested(
    app_and_service: tuple[FastAPI, ManagedConnections],  # noqa: F811
) -> None:
    _, service = app_and_service
    gateway = _with_gateway(service, ["openai:gpt-6-luna"])
    # A stored inference API key that no harness sends is not used either.
    created = _create(service, passthrough_families=list(HARNESS_FAMILIES))
    with pytest.raises(ManagedConnectionError, match="no model list to discover"):
        service.discover(created.id, user_id="alice")
    with pytest.raises(ManagedConnectionError, match="cannot be tested from the server"):
        service.run_model_test(created.id, "claude-haiku-5-5", "messages", user_id="alice")
    filled = service.fill_auto_models(created.id, user_id="alice")
    assert filled is not None and filled.auto_models is None
    assert [m for m in filled.models if m.get("auto")] == []
    assert gateway.bearers == []


# -- a refused launch stays visible ---------------------------------------------------


async def test_a_failed_native_start_stays_on_the_session_as_last_task_error(
    app_and_service: tuple[FastAPI, ManagedConnections],  # noqa: F811
) -> None:
    _, service = app_and_service
    store = service.session_store
    assert store is not None
    conversation = store.create_conversation(workspace="/work", runner_id="runner-1")
    error = SimpleNamespace(
        code="native_terminal_start_failed",
        message="Claude on this project's connection keeps your own login and needs a key.",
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


# -- a refused key is named on the session --------------------------------------------


async def _turn_ends(service: ManagedConnections, session: str, error: tuple[str, str] | None):
    """What the server stores when a turn fails with *error*, or starts when there is none."""
    detail = orchestration.ErrorDetail(code=error[0], message=error[1]) if error else None
    await orchestration._persist_session_status_error_labels(
        session, detail, service.session_store
    )
    assert service.session_store is not None
    return service.session_store.get_conversation(session).labels


@pytest.mark.parametrize(
    ("code", "message", "refused"),
    [
        (
            "codex_reauth_required",
            "Unauthorized. If this looks like an auth issue, running `codex login` may help.",
            True,
        ),
        (
            "claude_sdk_auth_failed",
            "Claude SDK provider authentication failed (authentication_failed, status=401). "
            "Sign in with `claude auth login`.",
            True,
        ),
        ("native_turn_error", "Invalid API key · Please run /login", True),
        ("executor_error", "gateway returned 401 Unauthorized (auth likely expired)", True),
        ("native_turn_error", "Check your COPILOT_PROVIDER_API_KEY.", True),
        ("native_turn_error", "API Error: 500 upstream failed", False),
        (
            "claude_sdk_auth_failed",
            "Claude SDK provider authentication failed (unknown, status=403).",
            False,
        ),
        ("claude_sdk_auth_failed", "Not logged in. Check your gateway auth.", True),
        (
            "native_turn_error",
            "Claude Code ended the turn with an API error (authentication_failed).",
            True,
        ),
        # A failed turn's message can be the assistant's reply or a tool's failure.
        ("native_turn_error", "The endpoint returns HTTP 401 for valid users.", False),
        ("native_turn_error", "The weather MCP server returned HTTP 401", False),
        ("native_turn_error", "git push: authentication failed", False),
        ("codex_reauth_required", "403 Forbidden", False),
    ],
    ids=[
        "codex",
        "claude-sdk",
        "claude-native",
        "codex-sdk",
        "copilot",
        "500",
        "403",
        "claude-sdk-no-status",
        "claude-category",
        "reply",
        "mcp",
        "git",
        "codex-403",
    ],
)
async def test_a_refused_key_is_named_on_the_session_until_the_next_turn(
    app_and_service: tuple[FastAPI, ManagedConnections],  # noqa: F811
    db_uri: str,
    code: str,
    message: str,
    refused: bool,
) -> None:
    _, service = app_and_service
    connection = _create(service, passthrough_families=None, passthrough_key=None, models=[])
    session = _session(
        service, db_uri, project_id=None, connection_id=connection.id, family="claude"
    )

    note = (await _turn_ends(service, session, (code, message))).get(
        PROJECT_CONNECTION_NOTE_LABEL_KEY
    )

    if not refused:
        assert note is None
        return
    assert note is not None and "refused the key" in note and f"'{connection.name}'" in note
    assert "Its owner can change the key" in note
    assert KEY not in note and "gateway.example.com" not in note
    assert PROJECT_CONNECTION_NOTE_LABEL_KEY not in await _turn_ends(service, session, None)


@pytest.mark.parametrize(
    ("fields", "said"),
    [
        (
            {"shared": True, "passthrough_families": None, "passthrough_key": None},
            "An administrator",
        ),
        ({}, "or your own sign-in"),
    ],
    ids=["shared", "passthrough"],
)
async def test_the_refused_key_note_says_who_can_act_and_fits_the_label(
    app_and_service: tuple[FastAPI, ManagedConnections],  # noqa: F811
    db_uri: str,
    fields: dict[str, Any],
    said: str,
) -> None:
    _, service = app_and_service
    connection = _create(service, name="n" * 100, **fields)
    session = _session(
        service, db_uri, project_id=None, connection_id=connection.id, family="claude"
    )

    labels = await _turn_ends(service, session, ("native_turn_error", "API Error: 401"))

    note = labels[PROJECT_CONNECTION_NOTE_LABEL_KEY]
    assert said in note and note.endswith(".") and len(note) <= 256


async def test_the_refused_key_note_does_not_replace_another_note(
    app_and_service: tuple[FastAPI, ManagedConnections],  # noqa: F811
    db_uri: str,
) -> None:
    _, service = app_and_service
    connection = _create(service, passthrough_families=None, passthrough_key=None, models=[])
    session = _session(
        service, db_uri, project_id=None, connection_id=connection.id, family="claude"
    )
    assert service.session_store is not None
    service.session_store.set_labels(session, {PROJECT_CONNECTION_NOTE_LABEL_KEY: "kept"})

    for error in (("native_turn_error", "API Error: 401"), None):
        labels = await _turn_ends(service, session, error)
        assert labels[PROJECT_CONNECTION_NOTE_LABEL_KEY] == "kept"


def test_a_turn_start_reads_only_the_note() -> None:
    asked: list[tuple[str, ...]] = []
    store = SimpleNamespace(get_labels=lambda _, keys: asked.append(keys) or {})

    project_connection_refusal._note_refused_key(MagicMock(), store, "conv_1", None)

    assert asked == [(PROJECT_CONNECTION_NOTE_LABEL_KEY,)]


async def test_a_session_without_a_connection_gets_no_refused_key_note(
    app_and_service: tuple[FastAPI, ManagedConnections],  # noqa: F811
) -> None:
    _, service = app_and_service
    store = service.session_store
    assert store is not None
    session = store.create_conversation(workspace="/work").id

    assert PROJECT_CONNECTION_NOTE_LABEL_KEY not in await _turn_ends(
        service, session, ("native_turn_error", "API Error: 401")
    )
    store.set_labels(session, {PROJECT_CONNECTION_NOTE_LABEL_KEY: "kept"})
    assert (await _turn_ends(service, session, None))[PROJECT_CONNECTION_NOTE_LABEL_KEY] == "kept"


def test_copilot_on_a_passthrough_key_needs_a_listed_model(
    app_and_service: tuple[FastAPI, ManagedConnections],  # noqa: F811
) -> None:
    _, service = app_and_service
    with pytest.raises(ManagedConnectionError, match="Copilot on a passthrough key needs a model"):
        _create(service, passthrough_families=["copilot"], models=[])
    created = _create(service, passthrough_families=["copilot"])
    with pytest.raises(ManagedConnectionError, match="needs a model"):
        service.update(created.id, {"models": []}, user_id="alice", is_admin=False)
