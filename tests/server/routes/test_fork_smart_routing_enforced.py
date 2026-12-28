"""A project that enforces a connection keeps prompt text away from the Smart Routing model."""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable, Iterator
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from omnigent._fork import project_connection_enforce, project_connection_launch
from omnigent._fork.project_connection_fork import connect_fork
from omnigent.project_connections import MANAGED_CONNECTION_LABEL_KEY, ProjectConnectionError
from omnigent.server import smart_routing
from omnigent.server.routes._sessions import orchestration
from omnigent.server.routing_backend import RoutingBackends
from omnigent.server.smart_routing import RoutingResult
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from tests.server.helpers import FakeCaps, FakeRoutingClient
from tests.server.routes.test_native_smart_routing_create import CLAUDE_MODEL
from tests.server.routes.test_project_connections_gates import (  # noqa: F401
    AGENT_ID,
    CID,
    ROUTING_LABEL,
    _stored_project,
    make_client,
)

MakeClient = Callable[[str, bool], httpx.AsyncClient]
PROMPT = "a prompt that stays in the project"
REASON = "Smart Routing would send the prompt to a model outside it"
ROUTED = {ROUTING_LABEL: "claude", MANAGED_CONNECTION_LABEL_KEY: CID}


def _config(enforce: bool) -> dict[str, Any]:
    binding = {"source": "managed", "connection_id": CID, "enforce": enforce}
    return {"connections": {"claude": binding}}


@pytest.fixture(autouse=True)
def _server_state(monkeypatch: pytest.MonkeyPatch) -> None:
    """Undo what the app of the test records for the server process."""
    monkeypatch.setattr(project_connection_launch, "_server_enabled", None)
    monkeypatch.setattr(project_connection_enforce, "_stores", None)


@pytest.fixture()
def router(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeRoutingClient]:
    """The model Smart Routing asks; its ``calls`` hold every text it was sent."""
    client = FakeRoutingClient(RoutingResult(model=CLAUDE_MODEL, rationale="sized"))
    caps = FakeCaps(
        routing_client=client, routing_backends=RoutingBackends(external=client, local=client)
    )
    monkeypatch.setattr("omnigent.runtime._globals._caps", caps)
    yield client


@pytest.mark.parametrize("enforce", [True, False])
@pytest.mark.parametrize(
    "asked",
    [
        {"cost_control_mode_override": "on"},
        {"subagent_routing_override": "on"},
        {"harness_override": "auto", "cost_control_mode_override": "on"},
    ],
)
async def test_a_new_session_with_smart_routing_is_refused_before_the_prompt_is_sent(
    make_client: MakeClient,  # noqa: F811
    db_uri: str,
    router: FakeRoutingClient,
    asked: dict[str, str],
    enforce: bool,
) -> None:
    async with make_client("project_connections", False) as client:
        body = {
            "agent_id": AGENT_ID,
            "project_id": _stored_project(db_uri, _config(enforce)),
            "smart_routing_message": PROMPT,
            **asked,
        }
        created = await client.post("/v1/sessions", json=body)
    assert (REASON in created.text) is enforce
    if enforce:
        assert created.status_code == 400
        assert router.calls == []


@pytest.mark.parametrize(("mode", "status"), [("on", 400), ("off", 200)])
async def test_a_session_with_smart_routing_is_not_moved_into_the_project(
    make_client: MakeClient,  # noqa: F811
    db_uri: str,
    mode: str,
    status: int,
) -> None:
    sessions = SqlAlchemyConversationStore(db_uri)
    async with make_client("project_connections", False) as client:
        project_id = _stored_project(db_uri, _config(True))
        session = sessions.create_conversation(
            agent_id=AGENT_ID, labels=ROUTED, cost_control_mode_override=mode
        )
        moved = await client.patch(f"/v1/sessions/{session.id}", json={"project_id": project_id})
    assert moved.status_code == status, moved.text
    assert (REASON in moved.text) is (status == 400)


@pytest.mark.parametrize(
    ("continued", "enforce", "refused"),
    # Another fork leaves the routing switches of its source behind.
    [(True, True, True), (True, False, False), (False, True, False)],
)
async def test_a_continuation_does_not_carry_smart_routing_into_the_project(
    db_uri: str, continued: bool, enforce: bool, refused: bool
) -> None:
    flags = SimpleNamespace(enabled=lambda _feature: True)
    request = SimpleNamespace(
        headers={}, app=SimpleNamespace(state=SimpleNamespace(feature_flags=flags))
    )

    async def fork() -> None:
        await connect_fork(
            request=request,
            project_store=SqlAlchemyProjectStore(db_uri),
            project_id=_stored_project(db_uri, _config(enforce)),
            user_id=None,
            source=SimpleNamespace(
                labels=ROUTED,
                harness_override=None,
                cost_control_mode_override="on",
                subagent_routing_override="on",
                terminal_launch_args=None,
            ),
            switching_agent=False,
            base_agent=SimpleNamespace(id="agent", name="agent", bundle_location=None),
            agent_cache=None,
            continuation_harness="claude-native" if continued else None,
            copy_model_settings=True,
            launch_args=(None, False),
            dropped_label_keys=frozenset(),
            extra_labels={},
        )

    if refused:
        with pytest.raises(ProjectConnectionError, match=REASON):
            await fork()
    else:
        await fork()


Send = Callable[[httpx.AsyncClient, str], Awaitable[str]]


async def _first_message(_client: httpx.AsyncClient, session_id: str) -> str:
    answer = await smart_routing.route_session_harness(
        PROMPT,
        session_id=session_id,
        harness_candidates=("claude-native",),
        catalog={"claude-native": [CLAUDE_MODEL]},
    )
    return str(answer[3])


async def _turn(_client: httpx.AsyncClient, session_id: str) -> str:
    answer = await smart_routing.route_turn_or_decline(
        "claude-native", PROMPT, session_id=session_id, catalog=[CLAUDE_MODEL]
    )
    return str(answer[2])


async def _terminal_prompt(client: httpx.AsyncClient, session_id: str) -> str:
    answer = await client.post(
        f"/v1/sessions/{session_id}/hooks/route-turn",
        json={"harness": "claude-native", "prompt": PROMPT, "model": CLAUDE_MODEL},
    )
    assert answer.status_code == 200, answer.text
    return await _routing_cards(client, session_id)


async def _subagent(client: httpx.AsyncClient, session_id: str) -> str:
    answer = await client.post(
        f"/v1/sessions/{session_id}/hooks/route-subagent",
        json={"harness": "claude-native", "task_name": "review", "prompt": PROMPT},
    )
    assert answer.status_code == 200, answer.text
    return await _routing_cards(client, session_id)


async def _advice(_client: httpx.AsyncClient, session_id: str) -> str:
    agents = [{"agent": "worker", "models": [CLAUDE_MODEL]}]
    answer = await orchestration._handle_advise_models_mcp(
        1,
        SimpleNamespace(id=session_id, agent_id=None),
        {"tasks": [{"title": "t", "task": PROMPT, "agents": agents}]},
        None,
        session_id=session_id,
    )
    return bytes(answer.body).decode()


async def _routing_cards(client: httpx.AsyncClient, session_id: str) -> str:
    """What the transcript says about routing."""
    items = (await client.get(f"/v1/sessions/{session_id}/items")).json()["data"]
    return json.dumps([item for item in items if item["type"] == "routing_decision"])


@pytest.mark.parametrize("send", [_first_message, _turn, _terminal_prompt, _subagent, _advice])
@pytest.mark.parametrize("child", [False, True])
async def test_a_running_session_sends_no_prompt_once_its_project_enforces(
    make_client: MakeClient,  # noqa: F811
    db_uri: str,
    router: FakeRoutingClient,
    monkeypatch: pytest.MonkeyPatch,
    send: Send,
    child: bool,
) -> None:
    switches = {"cost_control_mode_override": "on", "subagent_routing_override": "on"}
    sessions, projects = SqlAlchemyConversationStore(db_uri), SqlAlchemyProjectStore(db_uri)
    async with make_client("project_connections", False) as client:
        project_id = _stored_project(db_uri, _config(False))

        def session() -> str:
            made = sessions.create_conversation(
                agent_id=AGENT_ID, project_id=project_id, labels=ROUTED, **switches
            )
            if child:
                made = sessions.create_conversation(
                    agent_id=AGENT_ID, parent_conversation_id=made.id, labels=ROUTED, **switches
                )
            return made.id

        await send(client, session())
        assert PROMPT in router.calls[0][0], "routed as upstream while nothing is enforced"
        router.calls.clear()

        projects.update(project_id, user_id=None, config=_config(True))
        assert REASON in await send(client, session())
        assert router.calls == []

        # Without an answer about the project nothing is sent either.
        unread, stores = session(), project_connection_enforce._stores
        assert stores is not None
        broken = SimpleNamespace(get=lambda *_a, **_k: 1 / 0)
        monkeypatch.setattr(project_connection_enforce, "_stores", (broken, stores[1]))
        assert "could not check" in await send(client, unread)
        assert router.calls == []
