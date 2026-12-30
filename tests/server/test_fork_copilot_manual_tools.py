"""In Manual, Copilot without a terminal shows one card before Omnigent's own commands run."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest

from omnigent._fork import patches, unattended
from omnigent._fork.copilot_manual_tools import ASK_TOOLS, POLICY
from omnigent._fork.copilot_modes import EXECUTION_ENV, LABEL, MODE
from omnigent.inner.acp_executor import AcpAgentConfig, AcpExecutor
from omnigent.policies.types import EvaluationContext
from omnigent.runner import pending_approvals
from omnigent.runner.identity import RUNNER_TUNNEL_TOKEN_HEADER, token_bound_runner_id
from omnigent.runner.proxy_mcp_manager import ProxyMcpManager
from omnigent.runtime import get_conversation_store, session_stream
from omnigent.runtime.policies import builder
from omnigent.server.routes._sessions import orchestration
from omnigent.spec.types import Phase, PolicyAction
from tests.server.helpers import create_test_agent

patches.install()

_TOKEN = "token-of-the-bound-runner"
_SHELL = ("sys_os_shell", {"command": "echo hello"})


def _guarded(session: Any, harness: str, **options: bool) -> bool:
    specs = builder._required_approval_specs(session, harness, **options)
    return POLICY in [spec.name for spec in specs]


@pytest.mark.parametrize(
    ("harness", "mode", "asks"),
    [
        ("copilot", "manual", True),
        ("github-copilot", "manual", True),
        ("copilot", "assisted", False),
        ("copilot", "allow-all", False),
        ("copilot", None, False),
        # Copilot shows its own card here, and one is enough.
        ("copilot-native", "manual", False),
        ("acp:copilot-cli", "manual", False),
        ("claude-sdk", "manual", False),
        ("codex", "manual", False),
        ("acp:example", "manual", False),
    ],
)
def test_only_copilot_without_a_terminal_gets_the_guard(
    runtime_init: None, harness: str, mode: str | None, asks: bool
) -> None:
    store = get_conversation_store()
    labels = {LABEL: harness, MODE: mode} if mode else {}
    root = store.create_conversation(labels=labels)
    child = store.create_conversation(kind="sub_agent", parent_conversation_id=root.id)
    assert _guarded(root, harness) is asks
    # A sub-agent has no mode of its own.
    assert _guarded(child, harness) is asks
    # Here an approved ``sys_call_async`` has its inner tool judged: no second card.
    assert not _guarded(root, harness, native_tool_hook=True)


@pytest.mark.parametrize(
    ("own", "worker", "chosen", "root_asks", "child_asks"),
    [
        ("manual", None, None, True, True),
        ("plan", None, None, True, True),
        # Copilot knows no such mode, and asks.
        ("default", None, None, True, True),
        ("assisted", None, None, False, False),
        (None, None, None, False, False),
        # A sub-agent also has the mode of its own file.
        (None, "manual", None, False, True),
        ("manual", "assisted", None, True, True),
        # What a person chose for the session counts before the file.
        ("assisted", None, "manual", True, True),
        (None, "manual", "allow-all", False, True),
    ],
)
async def test_the_mode_of_an_agent_file_counts_too(
    policy_client: httpx.AsyncClient,
    own: str | None,
    worker: str | None,
    chosen: str | None,
    root_asks: bool,
    child_asks: bool,
) -> None:
    def executor(mode: str | None) -> dict[str, Any]:
        config = {"harness": "copilot", **({"permission_mode": mode} if mode else {})}
        return {"type": "omnigent", "config": config}

    agent = await create_test_agent(
        policy_client,
        executor=executor(own),
        sub_agents=[{"name": "worker", "executor": executor(worker)}],
    )
    store = get_conversation_store()
    labels = {LABEL: "copilot", MODE: chosen} if chosen else {}
    root = store.create_conversation(agent_id=agent["id"], labels=labels)
    child = store.create_conversation(
        kind="sub_agent",
        parent_conversation_id=root.id,
        agent_id=agent["id"],
        sub_agent_name="worker",
    )
    assert _guarded(root, "copilot") is root_asks
    assert _guarded(child, "copilot") is child_asks


def _file(harness: str, mode: str | None) -> dict[str, Any]:
    config = {"harness": harness, **({"permission_mode": mode} if mode else {})}
    return {"type": "omnigent", "config": config}


@pytest.mark.parametrize(
    ("harness", "mode"),
    [
        ("claude-sdk", "default"),
        ("claude-sdk", "acceptEdits"),
        ("codex", "manual"),
        ("claude-native", "plan"),
    ],
)
async def test_the_mode_in_the_file_of_another_agent_says_nothing_about_copilot(
    policy_client: httpx.AsyncClient, harness: str, mode: str
) -> None:
    """A run that nobody watches would refuse the tools of its Copilot worker."""
    agent = await create_test_agent(
        policy_client,
        executor=_file(harness, mode),
        sub_agents=[{"name": "worker", "executor": _file("copilot", None)}],
    )
    store = get_conversation_store()
    root = store.create_conversation(agent_id=agent["id"])
    child = store.create_conversation(
        kind="sub_agent",
        parent_conversation_id=root.id,
        agent_id=agent["id"],
        sub_agent_name="worker",
    )
    assert not _guarded(child, "copilot")


@pytest.mark.parametrize(
    ("worker", "chosen", "asks"),
    [
        ({"harness": "copilot", "permission_mode": "manual"}, None, True),
        ({"harness": "copilot"}, "manual", True),
        # The nearest choice of a person counts, not the root's.
        ({"harness": "copilot"}, "allow-all", False),
        ({"harness": "claude-sdk", "permission_mode": "default"}, None, False),
    ],
)
async def test_the_child_of_a_worker_asks_as_the_worker_does(
    policy_client: httpx.AsyncClient, worker: dict[str, str], chosen: str | None, asks: bool
) -> None:
    agent = await create_test_agent(
        policy_client,
        executor=_file("copilot", None),
        sub_agents=[{"name": "worker", "executor": {"type": "omnigent", "config": worker}}],
    )
    plain = await create_test_agent(policy_client, name="plain", executor=_file("copilot", None))
    store = get_conversation_store()
    root = store.create_conversation(agent_id=agent["id"])
    middle = store.create_conversation(
        kind="sub_agent",
        parent_conversation_id=root.id,
        agent_id=agent["id"],
        sub_agent_name="worker",
        labels={LABEL: "copilot", MODE: chosen} if chosen else {},
    )
    child = store.create_conversation(
        kind="sub_agent", parent_conversation_id=middle.id, agent_id=plain["id"]
    )
    assert child.root_conversation_id == root.id
    assert _guarded(child, "copilot") is asks
    assert not _guarded(root, "copilot")


def _async(tool: str, args: object) -> tuple[str, dict[str, object]]:
    return "sys_call_async", {"tool": tool, "args": args}


@pytest.mark.parametrize(
    ("tool", "arguments", "shown"),
    [
        (*_SHELL, "sys_os_shell('echo hello')"),
        ("sys_os_write", {"path": "a.txt", "content": "x"}, "sys_os_write('a.txt')"),
        ("sys_os_edit", {"path": "a.txt"}, "sys_os_edit('a.txt')"),
        ("sys_terminal_launch", {"terminal": "bash", "session": "s1"}, "bash/s1"),
        ("sys_terminal_send", {"terminal": "bash", "session": "s1", "text": "ls"}, "text='ls'"),
        (*_async("sys_os_shell", '{"command": "echo hello"}'), "sys_os_shell('echo hello')"),
        (*_async("sys_os_shell", "not json"), "sys_os_shell('')"),
        # The new session has no mode, so its own shell would not ask.
        (
            "sys_session_create",
            {"agent_id": "ag_1", "placement": "same_host"},
            "sys_session_create('ag_1')",
        ),
        ("sys_session_create", {"config_path": "a.yaml"}, "sys_session_create('a.yaml')"),
        ("sys_agent_download", {"dest_filename": "a.tar.gz"}, "sys_agent_download('a.tar.gz')"),
        # Upstream's review of scheduled work asks before this one, so ours stays silent.
        ("sys_watch_set", {"command": "gh pr checks"}, None),
        ("sys_os_read", {"path": "a.txt"}, None),
        # Gives the agent the text and writes no file.
        ("sys_files_download", {"file_id": "file_1"}, None),
        ("sys_terminal_read", {"terminal": "bash", "session": "s1"}, None),
        (*_async("web_search", '{"query": "x"}'), None),
    ],
)
async def test_which_calls_ask(
    policy_client: httpx.AsyncClient, tool: str, arguments: dict[str, Any], shown: str | None
) -> None:
    session_id = await _manual_session(policy_client)
    engine = builder.build_policy_engine(
        spec=_spec_of(session_id),
        conversation_id=session_id,
        conversation_store=get_conversation_store(),
    )
    result = await engine.evaluate(
        EvaluationContext(
            phase=Phase.TOOL_CALL,
            content={"name": tool, "arguments": arguments},
            tool_name=tool,
        )
    )
    ours = "Manual mode needs your approval."
    if shown is None:
        assert ours not in (result.reason or "")
        assert (result.action is PolicyAction.ASK) is (tool == "sys_watch_set")
    else:
        assert result.action is PolicyAction.ASK
        assert ours in result.reason and shown in result.reason


def _spec_of(session_id: str) -> Any:
    from omnigent.runtime import get_agent_cache, get_agent_store

    session = get_conversation_store().get_conversation(session_id)
    agent = get_agent_store().get(session.agent_id)
    return get_agent_cache().load(agent.id, agent.bundle_location).spec


async def _manual_session(client: httpx.AsyncClient) -> str:
    """A session that a person started on Copilot without a terminal, with Manual chosen."""
    agent = await create_test_agent(
        client, executor={"type": "omnigent", "config": {"harness": "copilot"}}
    )
    created = await client.post(
        "/v1/sessions", json={"agent_id": agent["id"], "permission_mode": "manual"}
    )
    return created.raise_for_status().json()["id"]


async def _call(
    client: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    session_id: str,
    call: tuple[str, dict[str, Any]],
    accept: bool,
) -> tuple[str, list[str], int]:
    """Run *call* as the runner does, and answer each card.

    :returns: What the agent reads, the cards' texts, and how often the tool ran.
    """
    await asyncio.to_thread(
        get_conversation_store().set_runner_id, session_id, token_bound_runner_id(_TOKEN)
    )
    monkeypatch.setitem(client.headers, RUNNER_TUNNEL_TOKEN_HEADER, _TOKEN)
    ran = 0

    def execute(_request: httpx.Request) -> httpx.Response:
        nonlocal ran
        ran += 1
        return httpx.Response(200, json={"result": {"output": "it ran"}})

    runner = httpx.AsyncClient(transport=httpx.MockTransport(execute), base_url="http://runner")
    monkeypatch.setattr(orchestration, "_get_runner_client", AsyncMock(return_value=runner))
    cards: list[str] = []

    async def answer() -> None:
        async for event in session_stream.subscribe(session_id):
            if event.get("type") == "response.elicitation_request":
                cards.append(json.dumps(event))
                while not pending_approvals.resolve(event["elicitation_id"], accept):
                    await asyncio.sleep(0.01)

    person = asyncio.create_task(answer())
    try:
        async with asyncio.timeout(20):
            output = await ProxyMcpManager(session_id=session_id, ap_client=client).call_tool(
                None, *call
            )
    finally:
        person.cancel()
        await runner.aclose()
    return output, cards, ran


@pytest.mark.parametrize("accept", [True, False], ids=["accept", "decline"])
@pytest.mark.parametrize("asks_too", [False, True], ids=["alone", "with-a-policy"])
@pytest.mark.parametrize(
    "call", [_SHELL, _async(_SHELL[0], json.dumps(_SHELL[1]))], ids=["now", "background"]
)
async def test_a_person_gets_one_card_and_the_answer_holds(
    policy_client: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    call: tuple[str, dict[str, Any]],
    asks_too: bool,
    accept: bool,
) -> None:
    session_id = await _manual_session(policy_client)
    if asks_too:
        policy = await policy_client.post(
            f"/v1/sessions/{session_id}/policies",
            json={
                "name": "ask",
                "type": "python",
                "handler": "omnigent.policies.builtins.safety.ask_on_os_tools",
            },
        )
        policy.raise_for_status()
    output, cards, ran = await _call(policy_client, monkeypatch, session_id, call, accept)
    [card] = cards
    # What the page shows, and the name that a terminal shows.
    params = json.loads(card)["params"]
    text = (
        "GitHub Copilot wants to run sys_os_shell('echo hello'). Manual mode needs your approval."
    )
    said, note = params["message"].split("\n")
    assert said.split("; ")[-1] == text and note.startswith("Without an answer the turn ends")
    assert asks_too or params["policy_name"] == "copilot_sdk_permission"
    assert "__" not in card
    assert ran == accept
    assert ("it ran" in output) is accept
    assert accept or "denied by user" in output


async def test_a_run_that_nobody_watches_is_refused_at_once(
    policy_client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The agent reads why, so it does not wait for a card that nobody sees."""
    session_id = await _manual_session(policy_client)
    get_conversation_store().update_scheduled_run_label(session_id, "run_1", action="begin")
    monkeypatch.setattr(unattended, "_person_streams", {})
    output, cards, ran = await _call(policy_client, monkeypatch, session_id, _SHELL, True)
    assert (cards, ran) == ([], 0)
    assert POLICY not in output
    assert "GitHub Copilot wants to run sys_os_shell('echo hello'). Manual mode needs" in output


async def test_copilot_over_acp_shows_the_card_itself(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Its request for our tool reaches a person, so the server adds no card."""
    monkeypatch.setenv(EXECUTION_ENV, "agent")
    executor = AcpExecutor(
        AcpAgentConfig(command="copilot --acp", permission_mode="manual"), cwd=str(tmp_path)
    )
    executor._elicitation_handler = card = AsyncMock(return_value=False)
    allowed, _ = await executor._decide_permission(
        {
            "toolCall": {"title": "omnigent-sys_os_shell", "kind": "other", "rawInput": _SHELL[1]},
            "options": [{"optionId": "no", "kind": "reject_once"}],
        }
    )
    assert not allowed
    card.assert_awaited_once()


def test_every_guarded_tool_exists() -> None:
    """A renamed tool would run without its card."""
    from omnigent.runner import tool_dispatch

    known = (
        tool_dispatch._OS_ENV_TOOLS
        | tool_dispatch._TERMINAL_TOOLS
        | tool_dispatch._SESSION_CREATE_TOOLS
        | tool_dispatch._AGENT_TOOLS
    )
    assert known >= ASK_TOOLS
