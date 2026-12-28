"""``/v1/managed-connections`` and binding them to projects, with real users and admins."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from unittest.mock import Mock

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI
from starlette.requests import HTTPConnection

from omnigent._fork import project_connections_topic
from omnigent.managed_connections import SHARED_OWNER, STORE_PROVIDER, ManagedConnections
from omnigent.runner.identity import token_bound_runner_id
from omnigent.runtime.agent_cache import AgentCache
from omnigent.server.app import create_app
from omnigent.server.auth import AuthProvider, UnifiedAuthProvider
from omnigent.server.feature_flags import resolve_feature_flags
from omnigent.stores.agent_store.sqlalchemy_store import SqlAlchemyAgentStore
from omnigent.stores.artifact_store.local import LocalArtifactStore
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.credential_store.local_cipher import LocalSecretCipher
from omnigent.stores.credential_store.secret_cipher import KmsSecretCipher
from omnigent.stores.credential_store.sqlalchemy_store import CredentialStore
from omnigent.stores.file_store.sqlalchemy_store import SqlAlchemyFileStore
from omnigent.stores.host_store import HostStore
from omnigent.stores.permission_store.sqlalchemy_store import SqlAlchemyPermissionStore
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore

KEY = "sk-live-1234567890abcdef"
BODY = {"name": "Team A", "gateway_url": "https://gateway.example.com", "api_key": KEY}


class _HeaderAuth(AuthProvider):
    def get_user_id(self, request: HTTPConnection) -> str | None:
        return request.headers.get("x-test-user")


@pytest_asyncio.fixture()
async def app_and_service(
    runtime_init: None, db_uri: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[tuple[FastAPI, ManagedConnections]]:
    monkeypatch.delenv("OMNIGENT_LOCAL_SINGLE_USER", raising=False)
    artifact_store = LocalArtifactStore(str(tmp_path / "artifacts"))
    permissions = SqlAlchemyPermissionStore(db_uri)
    permissions.ensure_user("root", is_admin=True)
    permissions.ensure_user("alice")
    permissions.ensure_user("bob")
    service = ManagedConnections(CredentialStore(db_uri, LocalSecretCipher(b"k" * 32)))
    app = create_app(
        agent_store=SqlAlchemyAgentStore(db_uri),
        file_store=SqlAlchemyFileStore(db_uri),
        conversation_store=SqlAlchemyConversationStore(db_uri),
        artifact_store=artifact_store,
        agent_cache=AgentCache(artifact_store=artifact_store, cache_dir=tmp_path / "cache"),
        project_store=SqlAlchemyProjectStore(db_uri),
        permission_store=permissions,
        auth_provider=_HeaderAuth(),
        managed_connections=service,
        feature_flags=resolve_feature_flags({"OMNIGENT_FEATURES": "project_connections"}),
    )
    yield app, service


async def test_routes_are_absent_while_the_release_flag_is_off(
    runtime_init: None, db_uri: str, tmp_path: Path
) -> None:
    artifact_store = LocalArtifactStore(str(tmp_path / "artifacts"))
    app = create_app(
        agent_store=SqlAlchemyAgentStore(db_uri),
        file_store=SqlAlchemyFileStore(db_uri),
        conversation_store=SqlAlchemyConversationStore(db_uri),
        artifact_store=artifact_store,
        agent_cache=AgentCache(artifact_store=artifact_store, cache_dir=tmp_path / "cache"),
        project_store=SqlAlchemyProjectStore(db_uri),
        managed_connections=ManagedConnections(
            CredentialStore(db_uri, LocalSecretCipher(b"k" * 32))
        ),
        feature_flags=resolve_feature_flags({}),
    )
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        assert (await c.get("/v1/managed-connections")).status_code == 404
        assert (await c.post("/v1/managed-connections", json=BODY)).status_code == 404
        vend = "/v1/managed-connections/" + "c" * 32 + "/session-credential?session=s"
        assert (await c.get(vend)).status_code == 404


def _as(app: FastAPI, user: str) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://test",
        headers={"x-test-user": user},
    )


async def test_keys_are_write_only_in_every_response(
    app_and_service: tuple[FastAPI, ManagedConnections],
) -> None:
    app, _ = app_and_service
    async with _as(app, "alice") as alice:
        created = await alice.post(
            "/v1/managed-connections", json={**BODY, "budget_key": "bk-0987654321fedcba"}
        )
        assert created.status_code == 200
        connection_id = created.json()["id"]
        responses = [
            created,
            await alice.get(f"/v1/managed-connections/{connection_id}"),
            await alice.get("/v1/managed-connections"),
            await alice.patch(f"/v1/managed-connections/{connection_id}", json={"name": "B"}),
        ]
    for response in responses:
        assert response.status_code == 200
        assert KEY not in response.text and "bk-0987654321fedcba" not in response.text
        assert response.headers["cache-control"] == "no-store"
    assert created.json()["api_key"] == "****cdef"
    assert created.json()["scope"] == "personal"


async def test_a_saved_http_url_can_be_replaced(
    app_and_service: tuple[FastAPI, ManagedConnections],
) -> None:
    app, service = app_and_service
    service._store.upsert(
        "alice",
        STORE_PROVIDER,
        account_id="legacy",
        secret={"api_key": KEY},
        metadata={"gateway_url": "http://gateway.example.com"},
    )
    async with _as(app, "alice") as alice:
        repaired = await alice.patch(
            "/v1/managed-connections/legacy",
            json={"gateway_url": "https://gateway.example.com", "api_key": KEY},
        )
    assert repaired.status_code == 200, repaired.text
    assert repaired.json()["gateway_url"] == "https://gateway.example.com"
    assert KEY not in repaired.text


async def test_personal_is_private_and_shared_is_admin_only(
    app_and_service: tuple[FastAPI, ManagedConnections],
) -> None:
    app, _ = app_and_service
    async with _as(app, "alice") as alice, _as(app, "bob") as bob, _as(app, "root") as root:
        mine = (await alice.post("/v1/managed-connections", json=BODY)).json()["id"]
        assert (await bob.get(f"/v1/managed-connections/{mine}")).status_code == 404
        assert (await bob.delete(f"/v1/managed-connections/{mine}")).status_code == 404

        refused = await alice.post("/v1/managed-connections", json={**BODY, "shared": True})
        assert refused.status_code == 403
        shared = (await root.post("/v1/managed-connections", json={**BODY, "shared": True})).json()
        assert shared["scope"] == "shared"

        listed = (await bob.get("/v1/managed-connections")).json()["data"]
        assert [c["id"] for c in listed] == [shared["id"]]
        assert (
            await alice.patch(f"/v1/managed-connections/{shared['id']}", json={"name": "x"})
        ).status_code == 403
        assert (await alice.delete(f"/v1/managed-connections/{shared['id']}")).status_code == 403
        assert (
            await root.patch(f"/v1/managed-connections/{shared['id']}", json={"name": "x"})
        ).status_code == 200
        assert (await root.delete(f"/v1/managed-connections/{shared['id']}")).status_code == 200
        assert (await alice.get(f"/v1/managed-connections/{shared['id']}")).status_code == 404


async def test_only_admins_create_shared_connections_by_any_route(
    app_and_service: tuple[FastAPI, ManagedConnections],
) -> None:
    app, _ = app_and_service
    async with _as(app, "alice") as alice, _as(app, "root") as root:
        # Not by creating one shared, nor by flipping a personal one, nor with a lookalike value.
        assert (
            await alice.post("/v1/managed-connections", json={**BODY, "shared": True})
        ).status_code == 403
        mine = (await alice.post("/v1/managed-connections", json=BODY)).json()["id"]
        flipped = await alice.patch(f"/v1/managed-connections/{mine}", json={"shared": True})
        assert flipped.status_code == 400
        assert (
            await root.post("/v1/managed-connections", json={**BODY, "shared": "true"})
        ).status_code == 400
        assert (await alice.get(f"/v1/managed-connections/{mine}")).json()["scope"] == "personal"
        listed = (await alice.get("/v1/managed-connections")).json()["data"]
        assert [c["scope"] for c in listed] == ["personal"]


async def test_invalid_input_is_a_400_and_unauthenticated_a_401(
    app_and_service: tuple[FastAPI, ManagedConnections],
) -> None:
    app, _ = app_and_service
    async with _as(app, "alice") as alice:
        bad = await alice.post("/v1/managed-connections", json={**BODY, "gateway_url": "ftp://x"})
        assert bad.status_code == 400 and KEY not in bad.text
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as anon:
        assert (await anon.get("/v1/managed-connections")).status_code == 401


async def test_keys_too_large_to_store_are_a_400_that_names_them(
    app_and_service: tuple[FastAPI, ManagedConnections],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """KMS encrypts a connection's keys as one value of at most 4096 bytes."""
    app, service = app_and_service
    kms = Mock()
    kms.encrypt.side_effect = lambda **call: {"CiphertextBlob": call["Plaintext"]}
    kms.decrypt.side_effect = lambda **call: {"Plaintext": call["CiphertextBlob"]}
    monkeypatch.setattr(service._rows._credentials, "_cipher", KmsSecretCipher("k", client=kms))
    large = {"api_key": "sk-made-up-" + "a" * 2100, "budget_key": "bk-made-up-" + "b" * 2100}
    async with _as(app, "alice") as alice:
        url = "/v1/managed-connections"
        connection_id = (await alice.post(url, json=BODY)).json()["id"]
        for refused in (
            await alice.post(url, json={**BODY, **large}),
            await alice.patch(f"{url}/{connection_id}", json=large),
        ):
            assert refused.status_code == 400
            message = refused.json()["error"]["message"]
            assert "Shorten api_key or budget_key" in message and "4096" in message
            assert "made-up" not in refused.text + caplog.text
        assert (await alice.get(f"{url}/{connection_id}")).json()["api_key"] == "****cdef"


async def test_a_project_binds_a_shared_connection_of_another_user(
    app_and_service: tuple[FastAPI, ManagedConnections],
) -> None:
    app, _ = app_and_service
    async with _as(app, "root") as root, _as(app, "bob") as bob, _as(app, "alice") as alice:
        shared = (
            await root.post("/v1/managed-connections", json={**BODY, "shared": True})
        ).json()["id"]
        personal = (
            await alice.post("/v1/managed-connections", json={**BODY, "harnesses": ["codex"]})
        ).json()["id"]
        project = (await bob.post("/v1/projects", json={"name": "p"})).json()["id"]

        bound = await bob.put(
            f"/v1/projects/{project}/connections/claude",
            json={"source": "managed", "connection_id": shared},
        )
        assert bound.status_code == 200
        assert bound.json()["config"]["connections"]["claude"]["connection_id"] == shared
        assert KEY not in bound.text

        # Another user's personal connection is invisible; a family it excludes is refused.
        other = await bob.put(
            f"/v1/projects/{project}/connections/codex",
            json={"source": "managed", "connection_id": personal},
        )
        assert other.status_code == 400
        own_project = (await alice.post("/v1/projects", json={"name": "q"})).json()["id"]
        wrong_family = await alice.put(
            f"/v1/projects/{own_project}/connections/claude",
            json={"source": "managed", "connection_id": personal},
        )
        assert wrong_family.status_code == 400


async def test_project_patch_checks_and_keeps_its_connections(
    app_and_service: tuple[FastAPI, ManagedConnections],
) -> None:
    app, _ = app_and_service
    async with _as(app, "bob") as bob, _as(app, "alice") as alice:
        personal = (await alice.post("/v1/managed-connections", json=BODY)).json()["id"]
        own = (await bob.post("/v1/managed-connections", json=BODY)).json()["id"]
        project = (await bob.post("/v1/projects", json={"name": "p"})).json()["id"]
        url = f"/v1/projects/{project}"

        def binding(connection_id: str) -> dict[str, object]:
            managed = {"source": "managed", "connection_id": connection_id}
            return {"connections": {"claude": managed}}

        # Another user's connection cannot be bound through the generic PATCH either.
        stolen = await bob.patch(url, json={"config": binding(personal)})
        assert stolen.status_code == 400, stolen.text
        assert (await bob.patch(url, json={"config": binding(own)})).status_code == 200

        # A config without the key keeps the binding; naming it as null clears it.
        kept = await bob.patch(url, json={"config": {"workspace": "/w"}})
        assert kept.json()["config"] == {"workspace": "/w", **binding(own)}
        cleared = await bob.patch(url, json={"config": {"workspace": "/w", "connections": None}})
        assert cleared.json()["config"] == {"workspace": "/w"}


BINDING = "runner-binding-token"
HOST = "a" * 32


def _routed_session(
    service: ManagedConnections, db_uri: str, *, owner: str, project_id: str, family: str
) -> str:
    """A session on a personal host, routed for *family* and bound to the runner of BINDING."""
    assert service.session_store is not None
    HostStore(db_uri).upsert_on_connect(HOST, "host", owner)
    conv = service.session_store.create_conversation(
        host_id=HOST,
        workspace="/work",
        project_id=project_id,
        runner_id=token_bound_runner_id(BINDING),
        labels={"omnigent.project_connection": f"{family}+isolated"},
    )
    SqlAlchemyPermissionStore(db_uri).grant(owner, conv.id, 4)
    return conv.id


async def test_a_personal_host_runner_fetches_its_own_sessions_key(
    app_and_service: tuple[FastAPI, ManagedConnections], db_uri: str
) -> None:
    app, service = app_and_service
    assert service.project_store is not None
    async with _as(app, "alice") as alice, _as(app, "bob") as bob:
        connection = (
            await alice.post("/v1/managed-connections", json={**BODY, "harnesses": ["claude"]})
        ).json()["id"]
        managed = {"source": "managed", "connection_id": connection}
        bound = (
            await alice.post(
                "/v1/projects", json={"name": "p", "config": {"connections": {"claude": managed}}}
            )
        ).json()["id"]
        unbound = (await alice.post("/v1/projects", json={"name": "q"})).json()["id"]
        # A codex binding the connection does not serve, as an older binding could be.
        codex = service.project_store.create(
            "c" * 32, "r", "alice", {"connections": {"codex": managed}}
        ).id
        session = _routed_session(
            service, db_uri, owner="alice", project_id=bound, family="claude"
        )
        url = f"/v1/managed-connections/{connection}/session-credential"

        async def ask(client: httpx.AsyncClient, session_id: str, token: str = BINDING):
            return await client.get(
                url,
                params={"session": session_id},
                headers={"X-Omnigent-Runner-Tunnel-Token": token},
            )

        vended = await ask(alice, session)
        assert vended.status_code == 200, vended.text
        assert vended.json()["api_key"] == KEY and vended.json()["connected"] is True
        assert vended.headers["cache-control"] == "no-store"

        # A sub-agent has no project or host of its own; it runs on its parent's runner.
        assert service.session_store is not None
        child = service.session_store.create_conversation(
            kind="sub_agent",
            parent_conversation_id=session,
            runner_id=token_bound_runner_id(BINDING),
            labels={"omnigent.project_connection": "claude+isolated"},
        )
        # It starts before its owner is stored: the parent's owner may ask, nobody else.
        assert (await ask(alice, child.id)).json()["connected"] is True
        assert (await ask(bob, child.id)).status_code == 403
        SqlAlchemyPermissionStore(db_uri).grant("alice", child.id, 4)

        # Any client can write the label of a harness's own sub-agent: without an owner of its
        # own, the row gets the key only on the runner of the session it says it belongs to.
        marked = service.session_store.create_conversation(
            kind="sub_agent",
            parent_conversation_id=session,
            runner_id=token_bound_runner_id("another-binding"),
            labels={
                "omnigent.project_connection": "claude+isolated",
                "omnigent.wrapper": "claude-code-native-ui-subagent",
            },
        ).id
        assert (await ask(alice, marked, "another-binding")).status_code == 403
        service.session_store.replace_runner_id(marked, token_bound_runner_id(BINDING))
        assert (await ask(alice, marked)).json()["connected"] is True
        assert (await ask(alice, child.id)).json()["connected"] is True
        elsewhere = service.session_store.create_conversation(
            kind="sub_agent",
            parent_conversation_id=session,
            runner_id=token_bound_runner_id("other-binding"),
            labels={"omnigent.project_connection": "claude+isolated"},
        )
        assert (await ask(alice, elsewhere.id, token="other-binding")).status_code == 403

        # Another user, or another runner's token, gets nothing.
        assert (await ask(bob, session)).status_code == 403
        assert (await ask(alice, session, token="other-binding")).status_code == 403
        missing = await alice.get(url, params={"session": session})
        assert missing.status_code == 403

        # The session's project must bind the connection for a family it serves.
        for project_id, family in ((unbound, "claude"), (codex, "codex")):
            other = _routed_session(
                service, db_uri, owner="alice", project_id=project_id, family=family
            )
            assert (await ask(alice, other)).json() == {"connected": False}


def test_a_sign_in_cannot_use_the_owner_id_of_shared_connections() -> None:
    from omnigent.server.routes import auth as sign_in

    assert project_connections_topic.SHARED_OWNER_ID == SHARED_OWNER
    provider = UnifiedAuthProvider("header", local_single_user=False, header_name="x-test-user")
    headers = [(b"x-test-user", SHARED_OWNER.encode())]
    assert provider.get_user_id(HTTPConnection({"type": "http", "headers": headers})) is None
    assert SHARED_OWNER in sign_in._RESERVED_USERS
