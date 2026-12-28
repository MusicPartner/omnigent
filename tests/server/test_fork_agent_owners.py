"""A host's hello changes a shared agent row only for the person the row belongs to alone."""

from __future__ import annotations

import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from omnigent.cli import _preregister_agent
from omnigent.db.utils import builtin_agent_id
from omnigent.errors import OmnigentError
from omnigent.factory.identity_store import SqlAlchemyProjectIdentityStore
from omnigent.factory.project_settings import SqlAlchemyFactorySettingsStore
from omnigent.server import app as server_app
from omnigent.server import fork_picker_agents
from omnigent.server.auth import LEVEL_OWNER
from omnigent.server.fork_agent_owners import agent_users, host_owners
from omnigent.server.routes import builtin_agents
from omnigent.spec import extract_safe
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.permission_store.sqlalchemy_store import SqlAlchemyPermissionStore
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from omnigent.stores.scheduled_task_store.sqlalchemy_store import (
    SqlAlchemyScheduledTaskStore,
)
from tests.server.routes.test_factory_identity_sessions import (  # noqa: F401
    _project_with_identity,
    client_for,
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
    client_with,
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
        self.online: dict[str, SimpleNamespace] = {}
        self.use(people.app)

    def use(self, app: Any) -> None:
        self.state = app.state
        # The start of a server sets it; an app of ``client_with`` is not started.
        hidden = getattr(app.state, "suppressed_agent_names", frozenset())
        self.state.suppressed_agent_names = hidden
        self.state.host_registry = SimpleNamespace(
            online_host_ids=lambda: list(self.online), get=self.online.get
        )
        fork_picker_agents.use_app(app)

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


async def _opened(client: httpx.AsyncClient, user: str, agent_id: str = MY_TOOL) -> tuple:
    """Open an agent by id, as a saved default does."""
    answer = await client.get(f"/v1/agents/{agent_id}", headers=_as(user))
    return answer.status_code, answer.json().get("name"), answer.json().get("harness")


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


async def test_a_host_that_is_offline_since_the_restart_keeps_the_row(
    fleet: Fleet, auth_client: httpx.AsyncClient
) -> None:
    """Both had ``my-tool``; only Bob's stored host still says so."""
    await _chat(auth_client, ALICE, MY_TOOL)
    await fleet.connect(BOB, _hello("bob-tool", "my-tool"))
    fleet.restart()

    await fleet.connect(ALICE, _hello("copilot-cli", my_tool="copilot-cli"))

    assert fleet.harness("my-tool") == "acp:my-tool"
    assert (await _offered(auth_client, BOB))[0] == {"bob-tool", "my-tool"}


async def test_a_row_of_unknown_owner_stays(fleet: Fleet) -> None:
    fleet.restart()
    await fleet.connect(ALICE, _hello("copilot-cli", left_over="copilot-cli"))
    assert fleet.harness("left-over") == "acp:left-over"


async def test_people_who_share_an_id_keep_the_row(
    fleet: Fleet, auth_client: httpx.AsyncClient
) -> None:
    await fleet.connect(BOB, _hello("bob-tool", "my-tool"))
    await fleet.connect(BOB, _hello("copilot-cli", my_tool="copilot-cli"))
    await fleet.connect(ALICE, _hello("copilot-cli", my_tool="copilot-cli"))
    assert fleet.harness("my-tool") == "acp:my-tool"

    # A saved default on the id opens as the agent each of them has now, and is not listed.
    for user in (ALICE, BOB):
        assert await _opened(auth_client, user) == (200, "copilot-cli", "acp:copilot-cli")
        assert (await _offered(auth_client, user))[0] == set()
    assert (await _opened(auth_client, "carol@example.com"))[0] == 404
    # Bob no longer has that agent.
    await fleet.connect(BOB, _hello("bob-tool"))
    assert (await _opened(auth_client, BOB))[0] == 404


@pytest.mark.parametrize("alice_online", [False, True])
async def test_nobody_takes_a_row_that_only_a_saved_default_uses(
    fleet: Fleet, auth_client: httpx.AsyncClient, alice_online: bool
) -> None:
    mine = _hello("copilot-cli", my_tool="copilot-cli")
    await fleet.connect(ALICE, mine)
    fleet.restart()
    if alice_online:
        await fleet.connect(ALICE, mine)

    await _chat(auth_client, BOB, MY_TOOL)
    # Made by hand: it claims the id as its own former one first.
    await fleet.connect(BOB, _hello("copilot-cli", my_tool="copilot-cli"))
    await fleet.connect(BOB, _hello("my-tool"))

    assert fleet.harness("my-tool") == "acp:copilot-cli"
    assert await _opened(auth_client, ALICE) == (200, "copilot-cli", "acp:copilot-cli")


async def test_a_renamed_row_stays_when_only_a_saved_default_uses_it(
    fleet: Fleet, auth_client: httpx.AsyncClient
) -> None:
    mine = _hello("copilot-cli", my_tool="copilot-cli")
    await fleet.connect(ALICE, mine)
    fleet.restart()

    await _chat(auth_client, BOB, MY_TOOL)
    await fleet.connect(BOB, _hello("copilot-cli--x", my_tool="copilot-cli--x"))
    assert fleet.harness("my-tool") == "acp:copilot-cli"

    await fleet.connect(ALICE, mine)
    assert await _opened(auth_client, ALICE) == (200, "copilot-cli", "acp:copilot-cli")
    await _chat(auth_client, ALICE, MY_TOOL)


async def _share_former_id(fleet: Fleet) -> None:
    """Alice and Bob both had ``my-tool``, which is ``copilot-cli`` on their hosts now."""
    await fleet.connect(BOB, _hello("my-tool"))
    for user in (BOB, ALICE):
        await fleet.connect(user, _hello("copilot-cli", my_tool="copilot-cli"))
    assert fleet.harness("my-tool") == "acp:my-tool"


async def test_a_new_chat_on_a_shared_former_id_uses_the_row_of_the_new_id(
    fleet: Fleet, auth_client: httpx.AsyncClient
) -> None:
    async def chat_agent(user: str) -> str:
        chat = await _chat(auth_client, user, MY_TOOL)
        return (await auth_client.get(f"/v1/sessions/{chat}", headers=_as(user))).json()[
            "agent_id"
        ]

    before = await _chat(auth_client, ALICE, MY_TOOL)
    await _share_former_id(fleet)
    for user in (ALICE, BOB):
        assert await chat_agent(user) == builtin_agent_id("copilot-cli")
    assert await _chat_harness(auth_client, ALICE, before) == "acp:my-tool"
    # Another person, and a person who still has the old id on one host, get what they ask for.
    assert await chat_agent("carol@example.com") == MY_TOOL
    await fleet.connect(BOB, _hello("my-tool"), "desktop")
    assert await chat_agent(BOB) == MY_TOOL


async def test_a_new_chat_uses_the_second_row_when_the_new_id_is_another_agents(
    fleet: Fleet, auth_client: httpx.AsyncClient
) -> None:
    carol, taken = "carol@example.com", "copilot-cli--x"
    fleet.ids[carol] = uuid.uuid4().hex
    await fleet.connect(carol, _hello(taken))
    await fleet.connect(carol, _hello("copilot-cli", **{taken: "copilot-cli"}))
    assert fleet.harness(taken) == "acp:copilot-cli"

    await fleet.connect(BOB, _hello("my-tool"))
    for user in (BOB, ALICE):
        await fleet.connect(user, _hello(taken, my_tool=taken))
    chat = await _chat(auth_client, ALICE, MY_TOOL)
    assert await _chat_harness(auth_client, ALICE, chat) == f"acp:{taken}"


@pytest.mark.parametrize(
    "asked",
    [
        {"execution_mode": "plan"},
        {"execution_mode": "autopilot", "permission_mode": "allow-all"},
        {"permission_mode": "allow-all"},
        {"project_id": "d" * 32},
    ],
)
async def test_a_shared_former_id_gets_the_modes_and_the_connection_of_the_new_agent(
    fleet: Fleet,
    client_with: Any,  # noqa: F811
    db_uri: str,
    asked: dict[str, str],
) -> None:
    client = client_with("unattended_sessions,project_connections")
    fleet.use(client._transport.app)
    binding = {"source": "managed", "connection_id": "0" * 32, "enforce": True}
    SqlAlchemyProjectStore(db_uri).create(
        "d" * 32, "p", ALICE, {"connections": {"copilot": binding}}
    )

    async def create() -> httpx.Response:
        body = {"agent_id": MY_TOOL, **asked}
        return await client.post("/v1/sessions", json=body, headers=_as(ALICE))

    assert (await create()).status_code == 400
    await _share_former_id(fleet)
    created = await create()
    assert created.status_code == 201, created.text
    assert created.json()["agent_id"] == builtin_agent_id("copilot-cli")


async def test_an_agent_with_another_persons_former_id_gets_its_own_row(
    fleet: Fleet, auth_client: httpx.AsyncClient
) -> None:
    async def listed(user: str) -> dict[str, str]:
        page = (await auth_client.get("/v1/agents?limit=100", headers=_as(user))).json()
        return {a["name"]: a["harness"] for a in page["data"] if a["name"].startswith("my-tool")}

    await _chat(auth_client, ALICE, MY_TOOL)
    await fleet.connect(ALICE, _hello("copilot-cli", my_tool="copilot-cli"))
    await fleet.connect(BOB, _hello("bob-tool", "my-tool"))
    second = builtin_agent_id("my-tool_2")
    chat = await _chat(auth_client, BOB, second)

    for _ in range(2):
        assert await listed(BOB) == {"my-tool_2": "acp:my-tool"}
        assert await listed(ALICE) == {}
        assert (await _opened(auth_client, ALICE, second))[0] == 404
        fleet.restart()

    # Made by hand: no host can claim the second row, not even with a chat on it.
    await _chat(auth_client, ALICE, second)
    fleet.hosts.delete_host(fleet.ids[BOB])
    hello = _hello("copilot-cli")
    hello.acp_former_ids = {"my-tool_2": "copilot-cli"}
    await fleet.connect(ALICE, hello)
    assert await _chat_harness(auth_client, BOB, chat) == "acp:my-tool"


async def test_a_role_on_a_shared_former_id_stays_usable(
    fleet: Fleet,
    client_with: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_with("factory")
    project_id, role_id = await _project_with_identity(client, db_uri, factory_on=True)
    SqlAlchemyProjectStore(db_uri).update(
        project_id, user_id=ALICE, config={"host_id": fleet.ids[ALICE], "workspace": "/work"}
    )
    url = f"/v1/projects/{project_id}/factory/identities/{role_id}/placement"

    async def view() -> dict[str, Any]:
        return (await client.get(url, headers=_as(ALICE))).json()

    async def choose() -> httpx.Response:
        body = {
            "agent": {"from": "server", "agent_id": MY_TOOL},
            "expected": (await view())["expected"],
        }
        return await client.put(url, json=body, headers=_as(ALICE))

    fleet.use(client._transport.app)
    await fleet.connect(BOB, _hello("my-tool"))
    assert (await choose()).status_code == 200
    await fleet.connect(ALICE, _hello("copilot-cli"))
    assert "does not have this agent" in (await view())["unavailable"]["agent"]
    assert (await choose()).status_code == 422

    await fleet.connect(ALICE, _hello("copilot-cli", my_tool="copilot-cli"))
    assert fleet.harness("my-tool") == "acp:my-tool"
    shown = await view()
    assert "agent" not in shown["unavailable"]
    assert "my-tool" not in {choice["label"] for choice in shown["choices"]["agent"]}
    assert (await choose()).status_code == 200


async def test_an_agent_registered_under_a_former_id_is_the_operators(
    fleet: Fleet, auth_client: httpx.AsyncClient, tmp_path: Path
) -> None:
    """``server --agent`` with the name of Alice's former id."""
    await _chat(auth_client, ALICE, MY_TOOL)
    await fleet.connect(ALICE, _hello("copilot-cli", my_tool="copilot-cli"))
    fleet.restart()
    bundle = server_app._build_acp_bundle(harness="claude-sdk", name="my-tool")
    state = fleet.stores
    source = extract_safe(bundle, tmp_path / "source")
    _preregister_agent(source, state.agent_store, state.artifact_store, state.agent_cache)
    fleet.state.suppressed_agent_names -= {"my-tool"}  # As ``omnigent server`` does.

    await fleet.connect(ALICE, _hello("copilot-cli", my_tool="copilot-cli"))
    for user in (ALICE, BOB):
        assert "my-tool" in (await _offered(auth_client, user))[0]
        assert await _opened(auth_client, user) == (200, "my-tool", "claude-sdk")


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
