"""The credential broker vends a managed key only to the session whose project binds it."""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI

from omnigent.gateway_discovery import gateway_policy_from_config
from omnigent.managed_connections import ManagedConnections
from omnigent.server.managed_connection_broker import resolve_managed_connection
from omnigent.server.routes.host_credentials import create_host_credentials_router
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.credential_store.local_cipher import LocalSecretCipher
from omnigent.stores.credential_store.sqlalchemy_store import CredentialStore
from omnigent.stores.host_store import HostStore
from omnigent.stores.permission_store.sqlalchemy_store import SqlAlchemyPermissionStore
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore

KEY = "sk-live-1234567890abcdef"
BODY = {
    "name": "Team A",
    "gateway_url": "https://gateway.example.com",
    "route": "/v1/router",
    "api_key": KEY,
    "models": [{"id": "main", "default": True}],
}
LEVEL_OWNER = 4
H1 = "a" * 32
H2 = "b" * 32


def _binding(connection_id: str) -> dict[str, object]:
    return {"connections": {"claude": {"source": "managed", "connection_id": connection_id}}}


class World:
    """A server with real stores: users, projects and sessions on hosts."""

    def __init__(self, db_uri: str) -> None:
        self.service = ManagedConnections(CredentialStore(db_uri, LocalSecretCipher(b"k" * 32)))
        self.projects = SqlAlchemyProjectStore(db_uri)
        self.sessions = SqlAlchemyConversationStore(db_uri)
        self.permissions = SqlAlchemyPermissionStore(db_uri)
        self.service.project_store = self.projects
        self.service.session_store = self.sessions
        self.hosts = HostStore(db_uri)

    def project(self, owner: str, config: dict[str, object] | None = None) -> str:
        self.permissions.ensure_user(owner)
        return self.projects.create(project_id := uuid.uuid4().hex, project_id, owner, config).id

    def session(
        self, owner: str, host_id: str, project_id: str | None, family: str = "claude"
    ) -> str:
        """A session routed for *family*, as the server labels it at creation."""
        self.hosts.upsert_on_connect(host_id, "host", owner)
        self.permissions.ensure_user(owner)
        conv = self.sessions.create_conversation(
            host_id=host_id,
            workspace="/work",
            project_id=project_id,
            labels={"omnigent.project_connection": f"{family}+isolated"},
        )
        self.permissions.grant(owner, conv.id, LEVEL_OWNER)
        return conv.id

    async def ask(self, user: str, connection_id: str, session_id: str, host_id: str = H1):
        return await resolve_managed_connection(
            user,
            store=self.service,
            connection_id=connection_id,
            session_id=session_id,
            host_id=host_id,
        )


@pytest.fixture
def world(runtime_init: None, db_uri: str) -> World:
    return World(db_uri)


async def test_vends_to_the_session_whose_own_project_binds_it(world: World) -> None:
    created = world.service.create(BODY, user_id="alice", allow_shared=False)
    session = world.session("alice", H1, world.project("alice", _binding(created.id)))
    payload = await world.ask("alice", created.id, session)
    assert payload is not None
    assert payload["api_key"] == KEY
    assert payload["base_url"] == "https://gateway.example.com/v1/router"
    assert payload["anthropic_base_url"] == "https://gateway.example.com"
    assert payload["models"] == [{"id": "main", "default": True, "anthropic_id": "main"}]


@pytest.mark.parametrize(
    ("gateway", "origins", "refused"),
    [
        ("https://gateway.example.com", ["https://gateway.example.com"], False),
        ("https://gateway.example.com", ["https://other.example.com"], True),
        ("https://gateway.example.com", [], False),
        # A loopback gateway needs an entry too, as it does when it is saved.
        ("http://127.0.0.1:4000", ["https://gateway.example.com"], True),
        ("http://127.0.0.1:4000", ["http://127.0.0.1:4000"], False),
        ("http://127.0.0.1:4000", [], False),
    ],
)
@pytest.mark.parametrize("shared", [False, True], ids=["personal", "shared"])
async def test_the_gateway_list_also_holds_for_a_connection_saved_before_it(
    world: World, gateway: str, origins: list[str], refused: bool, shared: bool
) -> None:
    created = world.service.create(
        {**BODY, "gateway_url": f"{gateway}/team", "shared": shared},
        user_id="alice",
        allow_shared=shared,
    )
    session = world.session("alice", H1, world.project("alice", _binding(created.id)))
    world.service.gateway_policy = gateway_policy_from_config(
        {"managed_connections": {"allowed_gateway_origins": origins}}
    )

    payload = await world.ask("alice", created.id, session)

    assert payload is not None
    if refused:
        assert payload == {
            "connected": False,
            "problem": "gateway_not_allowed",
            "gateway": gateway,
            "shared": shared,
            "enforced": True,
        }
    else:
        assert payload["api_key"] == KEY


async def test_refuses_a_session_in_another_project_than_the_binding_one(world: World) -> None:
    created = world.service.create(BODY, user_id="alice", allow_shared=False)
    world.project("alice", _binding(created.id))  # another project of alice binds it
    session = world.session("alice", H1, world.project("alice"))
    assert await world.ask("alice", created.id, session) is None


async def test_refuses_a_session_of_another_harness_family(world: World) -> None:
    created = world.service.create(BODY, user_id="alice", allow_shared=False)
    project = world.project("alice", _binding(created.id))  # bound for claude
    session = world.session("alice", H1, project, family="codex")
    assert await world.ask("alice", created.id, session) is None


async def test_refuses_a_session_in_a_project_of_somebody_else(world: World) -> None:
    """Sharing the project with the session's owner does not share its connection."""
    shared = world.service.create({**BODY, "shared": True}, user_id="root", allow_shared=True)
    session = world.session("bob", H1, world.project("alice", _binding(shared.id)))
    assert await world.ask("bob", shared.id, session) is None


async def test_refuses_a_session_without_a_project(world: World) -> None:
    created = world.service.create(BODY, user_id="alice", allow_shared=False)
    world.project("alice", _binding(created.id))
    session = world.session("alice", H1, None)
    assert await world.ask("alice", created.id, session) is None


async def test_refuses_another_host_owner_or_unknown_session(world: World) -> None:
    created = world.service.create(BODY, user_id="alice", allow_shared=False)
    session = world.session("alice", H1, world.project("alice", _binding(created.id)))
    assert await world.ask("alice", created.id, session, host_id=H2) is None
    # The launch token resolved to another user, who also cannot see alice's connection.
    assert await world.ask("bob", created.id, session) is None
    assert await world.ask("alice", created.id, "d" * 32) is None
    assert await world.ask("alice", created.id, "") is None


async def test_refuses_a_connection_the_projects_does_not_bind_or_that_is_missing(
    world: World,
) -> None:
    created = world.service.create(BODY, user_id="alice", allow_shared=False)
    other = world.service.create(BODY, user_id="alice", allow_shared=False)
    session = world.session("alice", H1, world.project("alice", _binding(created.id)))
    assert await world.ask("alice", other.id, session) is None
    assert await world.ask("alice", "0" * 32, session) is None
    assert (
        await resolve_managed_connection(
            "alice", store=world.service, session_id=session, host_id=H1
        )
        is None
    )


@pytest.mark.parametrize(("stored", "enforced"), [({}, True), ({"enforce": False}, False)])
async def test_the_reply_says_whether_the_project_enforces_the_connection(
    world: World, stored: dict[str, bool], enforced: bool
) -> None:
    created = world.service.create(BODY, user_id="alice", allow_shared=False)
    binding = _binding(created.id)
    binding["connections"]["claude"].update(stored)  # type: ignore[index]
    session = world.session("alice", H1, world.project("alice", binding))
    payload = await world.ask("alice", created.id, session)
    assert payload is not None and payload["enforced"] is enforced


async def test_a_session_of_a_non_owner_grantee_gets_nothing(world: World) -> None:
    created = world.service.create(BODY, user_id="alice", allow_shared=False)
    project = world.project("alice", _binding(created.id))
    world.hosts.upsert_on_connect(H1, "host", "alice")
    conv = world.sessions.create_conversation(host_id=H1, workspace="/work", project_id=project)
    world.permissions.ensure_user("alice")
    world.permissions.grant("alice", conv.id, 1)  # shared with alice, owned by nobody
    assert await world.ask("alice", created.id, conv.id) is None


async def test_a_shared_connection_bound_by_the_session_project_is_vended(world: World) -> None:
    shared = world.service.create({**BODY, "shared": True}, user_id="root", allow_shared=True)
    session = world.session("bob", H1, world.project("bob", _binding(shared.id)))
    payload = await world.ask("bob", shared.id, session)
    assert payload is not None and payload["api_key"] == KEY
    # A shared connection bound only by another project is still refused.
    elsewhere = world.session("bob", H1, world.project("bob"))
    assert await world.ask("bob", shared.id, elsewhere) is None


async def test_route_authenticates_by_launch_token_and_names_the_session(world: World) -> None:
    created = world.service.create(BODY, user_id="alice", allow_shared=False)
    session = world.session("alice", H1, world.project("alice", _binding(created.id)))
    unbound = world.session("alice", H1, None)

    class _Hosts:
        def resolve_launch_token(self, host_id: str, token: str):
            return SimpleNamespace(user_id="alice") if token == "good" else None

    app = FastAPI()
    app.state.managed_connections_store = world.service
    app.include_router(create_host_credentials_router(_Hosts()), prefix="/v1")
    path = f"/v1/hosts/{H1}/credentials/managed_connections"
    good = {"x-omnigent-host-token": "good"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        params = {"connection": created.id, "session": session}
        denied = await c.get(path, params=params, headers={"x-omnigent-host-token": "bad"})
        assert denied.status_code == 401 and KEY not in denied.text
        ok = await c.get(path, params=params, headers=good)
        assert ok.status_code == 200
        assert ok.headers["cache-control"] == "no-store"
        assert ok.json()["api_key"] == KEY and ok.json()["owner"] == "alice"
        for refused in (
            {"connection": created.id},  # no session named
            {"connection": created.id, "session": unbound},
            {"session": session},
            {"connection": created.id, "session": "not-an-id"},
        ):
            answer = await c.get(path, params=refused, headers=good)
            assert answer.json() == {"connected": False}
        other_host = await c.get(
            f"/v1/hosts/{H2}/credentials/managed_connections", params=params, headers=good
        )
        assert other_host.json() == {"connected": False}
        # Another provider with a store is no way to a managed key.
        app.state.other_store = world.service
        other = await c.get(f"/v1/hosts/{H1}/credentials/other", params=params, headers=good)
        assert other.status_code == 404 and KEY not in other.text
        for name, limit in (("connection", 64), ("session", 128)):
            oversized = await c.get(path, params={**params, name: "a" * (limit + 1)}, headers=good)
            assert oversized.status_code == 422 and KEY not in oversized.text


async def test_a_failing_resolver_answers_not_connected_and_uncached(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("store unavailable")

    monkeypatch.setattr(world.service, "session_binding", broken)
    app = FastAPI()
    app.state.managed_connections_store = world.service
    hosts = SimpleNamespace(resolve_launch_token=lambda *_: SimpleNamespace(user_id="alice"))
    app.include_router(create_host_credentials_router(hosts), prefix="/v1")  # type: ignore[arg-type]
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        answer = await c.get(
            f"/v1/hosts/{H1}/credentials/managed_connections",
            params={"connection": "0" * 32, "session": "1" * 32},
            headers={"x-omnigent-host-token": "good"},
        )
    assert answer.status_code == 200 and answer.json() == {"connected": False}
    assert answer.headers["cache-control"] == "no-store"
