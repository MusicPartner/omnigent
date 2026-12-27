"""A host's hello changes a shared agent row only for the person the row belongs to alone."""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from omnigent.db.utils import builtin_agent_id
from omnigent.errors import OmnigentError
from omnigent.factory.identity_store import SqlAlchemyProjectIdentityStore
from omnigent.factory.project_settings import SqlAlchemyFactorySettingsStore
from omnigent.server import app as server_app
from omnigent.server import fork_picker_agents
from omnigent.server.auth import LEVEL_OWNER
from omnigent.server.fork_agent_owners import agent_users, host_owners
from omnigent.server.routes import builtin_agents
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.permission_store.sqlalchemy_store import SqlAlchemyPermissionStore
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from omnigent.stores.scheduled_task_store.sqlalchemy_store import (
    SqlAlchemyScheduledTaskStore,
)
from tests.server.test_fork_picker_agents import (  # noqa: F401
    ALICE,
    BOB,
    _as,
    _connection,
    _hello,
    _offered,
    _row_harness,
    _seed,
    only_harness_rows,
    stores,
    two_people,
)

BOB_TOOL = builtin_agent_id("bob-tool")
MY_TOOL = builtin_agent_id("my-tool")


class Fleet:
    """The hosts of Alice and Bob, as the server sees them connect, leave and come back."""

    def __init__(self, stores: SimpleNamespace, people: SimpleNamespace) -> None:  # noqa: F811
        self.stores = stores
        self.hosts = people.hosts
        self.ids = dict(people.host_ids)
        self.state = people.app.state
        self.online: dict[str, SimpleNamespace] = {}
        self.state.host_registry = SimpleNamespace(
            online_host_ids=lambda: list(self.online), get=self.online.get
        )
        fork_picker_agents.use_app(people.app)

    async def connect(self, owner: str, hello: SimpleNamespace, name: str = "laptop") -> None:
        host_id = self.ids[owner] if name == "laptop" else uuid.uuid4().hex
        self.hosts.upsert_on_connect(
            host_id, name, owner, configured_harnesses=hello.configured_harnesses
        )
        self.online[host_id] = _connection(hello, owner)
        await fork_picker_agents.seed_for_connection(self.online[host_id])

    def restart(self) -> None:
        self.online.clear()
        self.state.suppressed_agent_names = _seed(self.stores)

    def harness(self, name: str) -> str:
        return _row_harness(self.stores, name)


@pytest.fixture()
def fleet(stores: SimpleNamespace, two_people: SimpleNamespace) -> Fleet:  # noqa: F811
    return Fleet(stores, two_people)


async def _chat(client: httpx.AsyncClient, user: str, agent_id: str) -> str:
    created = await client.post("/v1/sessions", json={"agent_id": agent_id}, headers=_as(user))
    assert created.status_code == 201, created.text
    return created.json()["id"]


async def _chat_harness(client: httpx.AsyncClient, user: str, chat: str) -> str:
    url = f"/v1/sessions/{chat}/agent"
    return (await client.get(url, headers=_as(user))).json()["harness"]


@pytest.mark.parametrize("restarted", [False, True])
@pytest.mark.parametrize("bob_online", [False, True])
@pytest.mark.parametrize(
    "hello",
    [
        _hello("my-tool", "copilot-cli", bob_tool="copilot-cli"),
        # Made by hand: it also claims what no config can give.
        _hello("copilot-cli", bob_tool="copilot-cli", left_over="copilot-cli", house_acp="x"),
        _hello("copilot-cli--bob-tool", bob_tool="copilot-cli--bob-tool"),
    ],
)
async def test_a_hello_does_not_change_the_agent_of_another_person(
    fleet: Fleet,
    auth_client: httpx.AsyncClient,
    hello: SimpleNamespace,
    bob_online: bool,
    restarted: bool,
) -> None:
    chat = await _chat(auth_client, BOB, BOB_TOOL)
    if restarted:
        fleet.restart()
    if bob_online:
        await fleet.connect(BOB, _hello("bob-tool"))

    await fleet.connect(ALICE, hello)

    assert fleet.harness("bob-tool") == "acp:bob-tool"
    assert await _offered(auth_client, BOB) == ({"bob-tool"}, set())
    agent = await auth_client.get(f"/v1/agents/{BOB_TOOL}", headers=_as(BOB))
    assert (agent.status_code, agent.json()["name"]) == (200, "bob-tool")
    for session in (chat, await _chat(auth_client, BOB, BOB_TOOL)):
        assert await _chat_harness(auth_client, BOB, session) == "acp:bob-tool"


async def test_a_chat_keeps_its_agent_after_its_owners_host_is_gone(
    fleet: Fleet, auth_client: httpx.AsyncClient
) -> None:
    chat = await _chat(auth_client, BOB, BOB_TOOL)
    fleet.hosts.delete_host(fleet.ids[BOB])
    fleet.restart()

    await fleet.connect(ALICE, _hello("copilot-cli", bob_tool="copilot-cli"))

    assert await _chat_harness(auth_client, BOB, chat) == "acp:bob-tool"


async def test_a_row_of_unknown_owner_stays(fleet: Fleet) -> None:
    fleet.restart()
    await fleet.connect(ALICE, _hello("copilot-cli", left_over="copilot-cli"))
    assert fleet.harness("left-over") == "acp:left-over"


async def test_people_who_share_an_id_keep_the_row(fleet: Fleet) -> None:
    await fleet.connect(BOB, _hello("bob-tool", "my-tool"))
    await fleet.connect(BOB, _hello("copilot-cli", my_tool="copilot-cli"))
    await fleet.connect(ALICE, _hello("copilot-cli", my_tool="copilot-cli"))
    assert fleet.harness("my-tool") == "acp:my-tool"


@pytest.mark.parametrize("restarted", [False, True])
async def test_the_row_of_one_person_with_two_hosts_follows_the_agent(
    fleet: Fleet, auth_client: httpx.AsyncClient, restarted: bool
) -> None:
    await fleet.connect(ALICE, _hello("my-tool"), "desktop")
    chat = await _chat(auth_client, ALICE, MY_TOOL)
    await fleet.connect(ALICE, _hello("copilot-cli", my_tool="copilot-cli"))
    assert fleet.harness("my-tool") == "acp:my-tool", "the other host still has the old id"

    if restarted:
        fleet.restart()
    fleet.online.clear()
    await fleet.connect(ALICE, _hello("copilot-cli", my_tool="copilot-cli"))

    assert await _chat_harness(auth_client, ALICE, chat) == "acp:copilot-cli"
    agent = await auth_client.get(f"/v1/agents/{MY_TOOL}", headers=_as(ALICE))
    assert (agent.status_code, agent.json()["name"]) == (200, "copilot-cli")


async def test_a_former_id_is_known_after_a_restart_and_no_other_host_takes_it(
    fleet: Fleet, auth_client: httpx.AsyncClient
) -> None:
    chat = await _chat(auth_client, ALICE, MY_TOOL)
    await fleet.connect(ALICE, _hello("copilot-cli", my_tool="copilot-cli"))
    fleet.restart()

    # Before any host is back: hidden, and named so the web does not offer it from the chat.
    assert await _offered(auth_client, ALICE) == (set(), {"my-tool"})
    agent = await auth_client.get(f"/v1/agents/{MY_TOOL}", headers=_as(ALICE))
    assert (agent.status_code, agent.json()["name"]) == (200, "copilot-cli")

    for _ in range(2):
        await fleet.connect(BOB, _hello("bob-tool", "my-tool"))
        assert await _chat_harness(auth_client, ALICE, chat) == "acp:copilot-cli"

    # Alice's own host with an older version gets the row back.
    await fleet.connect(ALICE, _hello("my-tool"))
    assert await _chat_harness(auth_client, ALICE, chat) == "acp:my-tool"
    assert (await _offered(auth_client, ALICE))[0] == {"my-tool"}


def test_a_host_that_never_named_its_agents_may_have_any(fleet: Fleet) -> None:
    assert host_owners(fleet.hosts, "bob-tool") == {BOB}
    assert host_owners(fleet.hosts, "bob") == set()
    fleet.hosts.upsert_on_connect(uuid.uuid4().hex, "old", "carol@example.com")
    assert host_owners(fleet.hosts, "bob-tool") == {BOB, "carol@example.com"}


def test_the_users_of_an_agent_are_found_wherever_it_is_used(
    fleet: Fleet,
    db_uri: str,
) -> None:
    chats = SqlAlchemyConversationStore(db_uri)
    permissions = SqlAlchemyPermissionStore(db_uri)
    projects = SqlAlchemyProjectStore(db_uri)

    def user(name: str) -> str:
        permissions.ensure_user(name)
        return name

    assert agent_users(chats, BOB_TOOL) == set()

    root = chats.create_conversation(agent_id=MY_TOOL)
    permissions.grant(user("parent@example.com"), root.id, LEVEL_OWNER)
    chats.create_conversation(
        kind="sub_agent", title="t:n", parent_conversation_id=root.id, agent_id=BOB_TOOL
    )
    assert agent_users(chats, BOB_TOOL) == {"parent@example.com"}

    SqlAlchemyScheduledTaskStore(db_uri).create(
        uuid.uuid4().hex, "s", "Go", "FREQ=DAILY", user("timer@example.com"), BOB_TOOL, "UTC"
    )
    projects.create(
        uuid.uuid4().hex, "p", user("default@example.com"), config={"agent_id": BOB_TOOL}
    )
    projects.create(uuid.uuid4().hex, "q", user("other@example.com"), config={"model": "m"})
    project_id = uuid.uuid4().hex
    projects.create(project_id, "r", user(ALICE))
    SqlAlchemyFactorySettingsStore(db_uri).update(
        project_id, actor_user_id=ALICE, changes={"enabled": True}
    )
    SqlAlchemyProjectIdentityStore(db_uri).create_identity(
        project_id, actor_user_id=ALICE, name="Reviewer", agent_id=BOB_TOOL
    )
    known = {"parent@example.com", "timer@example.com", "default@example.com", ALICE}
    assert agent_users(chats, BOB_TOOL) == known

    chats.create_conversation(agent_id=BOB_TOOL)
    assert agent_users(chats, BOB_TOOL) == known | {None}


def test_only_an_agent_a_person_can_see_takes_its_name(fleet: Fleet) -> None:
    def install(name: str) -> Any:
        bundle = server_app._build_acp_bundle(harness="claude-sdk", name=name)
        state = fleet.stores
        return builtin_agents.install_user_agent(
            state.agent_store,
            state.artifact_store,
            state.agent_cache,
            owner=ALICE,
            name=name,
            bundle_bytes=bundle,
        )

    installed = install("bob-tool")
    assert (installed.name, installed.id == BOB_TOOL) == ("bob-tool", False)
    for name in ("my-tool", "house-acp", "claude-native-ui"):
        with pytest.raises(OmnigentError, match="is a server agent"):
            install(name)
