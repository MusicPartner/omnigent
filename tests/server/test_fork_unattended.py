"""Unattended sessions decline approval requests without parking the harness."""

import asyncio
import contextvars
import dataclasses
import json
from typing import Any
from unittest.mock import AsyncMock, Mock, call

import httpx
import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from starlette.datastructures import Headers

from omnigent._fork import unattended
from omnigent._fork.copilot_modes import EXECUTION_ENV
from omnigent._fork.unattended import COPILOT, EXECUTION, LABEL, MODE, review_env
from omnigent.entities import Conversation
from omnigent.entities.session_resources import terminal_resource_id
from omnigent.native.bridge_labels import CLAUDE_NATIVE_BRIDGE_ID_LABEL_KEY
from omnigent.policies.types import PolicyAction, PolicyResult
from omnigent.runner.identity import ORCHESTRATION_SOURCE_HEADER, RUNNER_TUNNEL_TOKEN_HEADER
from omnigent.runner.native.orchestration import (
    _REPL_TERMINAL_NAME,
    _REPL_TERMINAL_SESSION_KEY,
)
from omnigent.server.auth import LEVEL_EDIT, LEVEL_OWNER, LEVEL_READ
from omnigent.server.feature_flags import resolve_feature_flags
from omnigent.server.routes._sessions import common, helpers, orchestration
from omnigent.server.routes.sessions import routes_hooks
from omnigent.server.schemas import SessionCreateRequest
from omnigent.spec.types import Phase
from omnigent.stores.conversation_store import SCHEDULED_TASK_RUN_LABEL_KEY
from tests.server.helpers import create_test_agent, policy_tool_call_request

LATE = "conv_" + "0" * 31 + "1"
# The open stream of a person on a server without sign-in.
PERSON = (None, None, None)  # an open stream: no viewer, so nothing is looked up


@pytest.mark.parametrize(
    "harness,mode",
    [
        ("claude-native", "auto"),
        ("codex-native", "approve-for-me"),
        ("claude-sdk", "assisted"),
        ("codex", "assisted"),
        ("acp:example", "assisted"),
        ("copilot", "assisted"),
        ("acp:copilot-cli", "assisted"),
        ("claude-sdk", None),
        ("codex", None),
        ("acp:example", None),
        ("copilot", "manual"),
        ("acp:copilot-cli", "manual"),
        ("copilot-native", "manual"),
        ("copilot-native", "assisted"),
    ],
)
async def test_unattended_review(
    policy_client: httpx.AsyncClient,
    policy_app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
    harness: str,
    mode: str | None,
) -> None:
    client, app = policy_client, policy_app
    agent = await create_test_agent(
        client, executor={"type": "omnigent", "config": {"harness": harness}}
    )
    body = {"agent_id": agent["id"]}
    if mode:
        body["permission_mode"] = mode
    off = await client.post("/v1/sessions", json=body)
    if mode in ("manual", "assisted"):
        assert off.status_code == 400
    else:
        assert LABEL not in off.raise_for_status().json()["labels"]
    app.state.feature_flags = resolve_feature_flags({"OMNIGENT_FEATURES": "unattended_sessions"})
    excluded = await client.post(
        "/v1/sessions", json={**body, "parent_session_id": agent["_session_id"]}
    )
    if mode in ("manual", "assisted"):
        assert excluded.status_code == 400
    else:
        assert LABEL not in excluded.raise_for_status().json()["labels"]
    for key, value in [(LABEL, harness), (MODE, "assisted")]:
        forged = await client.post("/v1/sessions", json={**body, "labels": {key: value}})
        assert forged.status_code == 400
    created = await client.post("/v1/sessions", json=body)
    assert created.is_success, created.text
    session = created.json()
    assert session["labels"].get(LABEL) == (harness if mode else None)
    if COPILOT.get(harness):
        target = COPILOT[harness]
        assert review_env(session["labels"], target) == {
            f"HARNESS_{target.upper()}_PERMISSION_MODE": mode,
            EXECUTION_ENV: "agent",
        }
        assert review_env(session["labels"], "other") == {}
    else:
        assert review_env(session["labels"], "acp") == {}
    path = f"/v1/sessions/{session['id']}/policies"
    policy = await client.post(
        path,
        json={
            "name": "guard",
            "type": "python",
            "handler": "omnigent.policies.builtins.orchestration.blast_radius",
            "factory_params": {"gate_pushes": True},
        },
    )
    policy.raise_for_status()
    gate = AsyncMock(return_value=False)
    stream = Mock()
    monkeypatch.setattr(routes_hooks, "_hold_native_ask_gate", gate)
    monkeypatch.setattr(helpers, "session_stream", stream)
    if mode in (None, "manual"):
        await client.post(
            f"{path}/evaluate", json=policy_tool_call_request("PowerShell", {"command": "& $tool"})
        )
        gate.assert_awaited_once()
        return
    for command, kind in [
        ("& $tool", "unanalysable"),
        ("Remove-Item -Recurse x", "policy"),
        ("Clear-Disk -Number 1", None),
    ]:
        payload = policy_tool_call_request("PowerShell", {"command": command})
        response = await client.post(f"{path}/evaluate", json=payload)
        verdict = response.raise_for_status().json()
        assert verdict["result"] == "POLICY_ACTION_DENY", verdict
        gate.assert_not_awaited()
        if kind:
            event = stream.publish.call_args.args[1]
            assert (event["tool"], event["kind"], event["mode"]) == ("PowerShell", kind, mode)
            assert event["reason"] == (
                "PowerShell did not run, because nobody is watching this session. "
                + verdict["reason"]
            )
            assert verdict.get("data") == (
                {"unattended_rejection": True} if harness == "acp:example" else None
            )
            assert ("Write the command in a simpler form" in verdict["reason"]) == (
                kind == "unanalysable"
            )
        else:
            assert "irreversible" in verdict["reason"]
    stream.reset_mock()
    monkeypatch.setattr(orchestration, "_pending_policy_ask_writes", {})
    mcp = await client.post(
        f"/v1/sessions/{session['id']}/mcp",
        json={
            "jsonrpc": "2.0",
            "method": "tools/call",
            "id": 1,
            "params": {"name": "PowerShell", "arguments": {"command": "& $tool"}},
        },
    )
    error = mcp.raise_for_status().json()["error"]
    assert "Write the command in a simpler form" in error["message"]
    assert stream.publish.call_args.args[1]["type"] == "response.policy_denied"
    assert error["message"] in stream.publish.call_args.args[1]["reason"]
    # A rejected ASK leaves nothing behind that a later answer could apply.
    assert not orchestration._pending_policy_ask_writes
    app.state.feature_flags = resolve_feature_flags({})
    await client.post(
        f"{path}/evaluate", json=policy_tool_call_request("PowerShell", {"command": "& $tool"})
    )
    gate.assert_awaited_once()


async def test_clear_successor_drops_copied_review_labels(
    policy_client: httpx.AsyncClient, policy_app: FastAPI
) -> None:
    policy_app.state.feature_flags = resolve_feature_flags(
        {"OMNIGENT_FEATURES": "unattended_sessions"}
    )
    agent = await create_test_agent(
        policy_client, executor={"type": "omnigent", "config": {"harness": "claude-native"}}
    )
    copied = {LABEL: "claude-native", MODE: "assisted"}
    forged = await policy_client.post(
        "/v1/sessions", json={"agent_id": agent["id"], "labels": copied}
    )
    assert forged.status_code == 400
    successor = await policy_client.post(
        "/v1/sessions",
        json={
            "agent_id": agent["id"],
            "labels": {**copied, CLAUDE_NATIVE_BRIDGE_ID_LABEL_KEY: "b1"},
        },
    )
    labels = successor.raise_for_status().json()["labels"]
    assert LABEL not in labels and MODE not in labels
    assert labels[CLAUDE_NATIVE_BRIDGE_ID_LABEL_KEY] == "b1"


# What a copy that no person started keeps of each choice.
UNATTENDED_COPIES = [
    ("allow-all", "agent", set()),
    ("allow-all", "plan", {LABEL, MODE, EXECUTION}),
    ("assisted", "agent", {LABEL, MODE}),
    ("assisted", "plan", {LABEL, MODE, EXECUTION}),
    ("manual", "plan", {LABEL, MODE, EXECUTION}),
    ("manual", "autopilot", {LABEL, MODE}),
]


@pytest.mark.parametrize("mode,execution,kept", UNATTENDED_COPIES)
@pytest.mark.parametrize("header", [None, RUNNER_TUNNEL_TOKEN_HEADER, ORCHESTRATION_SOURCE_HEADER])
@pytest.mark.parametrize(
    "features", ["unattended_sessions", "unattended_sessions,project_connections"]
)
async def test_an_agents_copy_of_a_session_is_never_looser_than_the_choice(
    policy_client: httpx.AsyncClient,
    policy_app: FastAPI,
    header: str | None,
    features: str,
    mode: str,
    execution: str,
    kept: set[str],
) -> None:
    policy_app.state.feature_flags = resolve_feature_flags({"OMNIGENT_FEATURES": features})
    agent = await create_test_agent(
        policy_client, executor={"type": "omnigent", "config": {"harness": "copilot"}}
    )
    body = {"agent_id": agent["id"], "permission_mode": mode, "execution_mode": execution}
    source = (await policy_client.post("/v1/sessions", json=body)).raise_for_status().json()
    copy = await policy_client.post(
        f"/v1/sessions/{source['id']}/fork",
        json={},
        headers={header: source["id"]} if header else {},
    )
    labels = copy.raise_for_status().json()["labels"]
    chosen = {LABEL: "copilot", MODE: mode, EXECUTION: execution}
    assert {key: value for key, value in labels.items() if key in chosen} == {
        key: value for key, value in chosen.items() if key in kept or header is None
    }


@pytest.mark.parametrize("mode,execution,kept", UNATTENDED_COPIES)
def test_a_scheduled_run_is_never_looser_than_the_choice(
    mode: str, execution: str, kept: set[str]
) -> None:
    from omnigent._fork import patches

    patches.install()
    from omnigent.server.scheduled import fire

    labels = {LABEL: "copilot", MODE: mode, EXECUTION: execution}
    dropped = fire.run_copy_dropped_label_keys(labels, agent_changed=False)
    assert labels.keys() - dropped == kept
    # Assisted review of another harness is no mode an agent sets.
    other = {LABEL: "claude-sdk", MODE: "assisted"}
    assert other.keys() <= fire.run_copy_dropped_label_keys(other, agent_changed=False)


@pytest.mark.parametrize("header", [None, RUNNER_TUNNEL_TOKEN_HEADER])
@pytest.mark.parametrize("mode", ["allow-all", "manual"])
async def test_a_copy_on_another_agent_runs_in_that_agents_mode(
    policy_client: httpx.AsyncClient, policy_app: FastAPI, header: str | None, mode: str
) -> None:
    from omnigent.server.scheduled import fire

    policy_app.state.feature_flags = resolve_feature_flags(
        {"OMNIGENT_FEATURES": "unattended_sessions"}
    )
    agent, other = [
        await create_test_agent(
            policy_client, name=name, executor={"type": "omnigent", "config": config}
        )
        for name, config in (
            ("open-agent", {"harness": "copilot"}),
            ("strict-agent", {"harness": "copilot", "permission_mode": "manual"}),
        )
    ]
    body = {"agent_id": agent["id"], "permission_mode": mode, "execution_mode": "plan"}
    source = (await policy_client.post("/v1/sessions", json=body)).raise_for_status().json()
    copy = await policy_client.post(
        f"/v1/sessions/{source['id']}/fork",
        json={"agent_id": other["id"]},
        headers={header: source["id"]} if header else {},
    )
    review_keys = {LABEL, MODE, EXECUTION}
    assert not review_keys & copy.raise_for_status().json()["labels"].keys()
    assert review_keys <= fire.run_copy_dropped_label_keys(source["labels"], agent_changed=True)


@pytest.mark.parametrize("key", [LABEL, MODE, EXECUTION])
async def test_a_policy_cannot_write_a_review_label(db_uri: str, key: str) -> None:
    """Neither a verdict's label write nor a label the agent's spec declares reaches the store."""
    from omnigent._fork import patches
    from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore

    patches.install()
    from omnigent.errors import OmnigentError
    from omnigent.runtime.policies.builder import _seed_and_load_labels
    from omnigent.runtime.policies.engine import PolicyEngine
    from omnigent.spec.types import LabelDef

    store = SqlAlchemyConversationStore(db_uri)
    session = store.create_conversation()
    engine = PolicyEngine(
        policies=[],
        label_defs={},
        ask_timeout=30,
        conversation_id=session.id,
        initial_labels={},
        conversation_store=store,
    )
    with pytest.raises(OmnigentError):
        engine.apply_label_writes({key: "allow-all", "other": "1"})
    with pytest.raises(OmnigentError):
        _seed_and_load_labels(
            conversation_id=session.id,
            label_defs={key: LabelDef(initial="allow-all")},
            conversation_store=store,
        )
    # The exemption for a /clear successor is the session route's, not a policy's.
    with pytest.raises(OmnigentError):
        engine.apply_label_writes({key: "allow-all", CLAUDE_NATIVE_BRIDGE_ID_LABEL_KEY: "b1"})
    assert not {key, "other"} & store.get_conversation(session.id).labels.keys()


@pytest.mark.parametrize(
    "harness", ["copilot", "copilot-native", "claude-sdk", "codex", "acp:example"]
)
async def test_refuse_unrestricted_modes(
    policy_client: httpx.AsyncClient, policy_app: FastAPI, harness: str
) -> None:
    policy_app.state.feature_flags = resolve_feature_flags(
        {"OMNIGENT_FEATURES": "unattended_sessions"}
    )
    agent = await create_test_agent(
        policy_client, executor={"type": "omnigent", "config": {"harness": harness}}
    )
    for extra in [
        {"permission_mode": "assisted", "terminal_launch_args": ["--yolo"]},
        *(
            {"permission_mode": mode}
            for mode in ("bypassPermissions", "dontAsk", "full-access")
            + (() if harness in COPILOT else ("allow-all",))
        ),
        *(
            {"terminal_launch_args": [arg]}
            for arg in (
                "--yolo",
                "--allow-all",
                "--allow-all-tools",
                "--permission-mode=bypassPermissions",
            )
        ),
    ]:
        response = await policy_client.post(
            "/v1/sessions", json={"agent_id": agent["id"], **extra}
        )
        assert response.status_code == 400, extra


@pytest.mark.parametrize("harness", list(COPILOT))
async def test_copilot_modes_are_server_owned_and_flag_gated(
    policy_client: httpx.AsyncClient, policy_app: FastAPI, harness: str
) -> None:
    client = policy_client
    agent = await create_test_agent(
        client, executor={"type": "omnigent", "config": {"harness": harness}}
    )
    body = {"agent_id": agent["id"], "permission_mode": "allow-all", "execution_mode": "plan"}
    assert (await client.post("/v1/sessions", json=body)).status_code == 400
    policy_app.state.feature_flags = resolve_feature_flags(
        {"OMNIGENT_FEATURES": "unattended_sessions"}
    )
    created = (await client.post("/v1/sessions", json=body)).raise_for_status().json()
    assert created["labels"][MODE] == "allow-all" and created["labels"][EXECUTION] == "plan"
    if target := COPILOT[harness]:
        assert review_env(created["labels"], target) == {
            f"HARNESS_{target.upper()}_PERMISSION_MODE": "allow-all",
            EXECUTION_ENV: "plan",
        }
    # The worker of the terminal gets nothing: only its launch sets the mode.
    assert review_env(created["labels"], "copilot-native") == {}
    # An execution mode alone keeps the default review, which is then applied and read back.
    only = await client.post(
        "/v1/sessions", json={"agent_id": agent["id"], "execution_mode": "plan"}
    )
    assert only.raise_for_status().json()["labels"][MODE] == "manual"
    for refused in (
        {"execution_mode": "yolo"},
        {
            "execution_mode": "plan",
            "terminal_launch_args": ["--plan"],
            "permission_mode": "manual",
        },
        {"permission_mode": "allow-all", "parent_session_id": agent["_session_id"]},
        {"execution_mode": "plan", "parent_session_id": agent["_session_id"]},
        {"labels": {EXECUTION: "plan"}},
    ):
        response = await client.post("/v1/sessions", json={"agent_id": agent["id"], **refused})
        assert response.status_code == 400, refused


@pytest.mark.parametrize("harness", list(COPILOT))
@pytest.mark.parametrize("mode", [None, "manual", "assisted", "allow-all"])
async def test_copilot_acp_takes_autopilot_only_with_allow_all(
    policy_client: httpx.AsyncClient, policy_app: FastAPI, harness: str, mode: str | None
) -> None:
    """Its autopilot turns Allow all on, so every turn of a stricter session would stop."""
    policy_app.state.feature_flags = resolve_feature_flags(
        {"OMNIGENT_FEATURES": "unattended_sessions"}
    )
    agent = await create_test_agent(
        policy_client, executor={"type": "omnigent", "config": {"harness": harness}}
    )
    body = {"agent_id": agent["id"], "execution_mode": "autopilot"}
    if mode:
        body["permission_mode"] = mode
    created = await policy_client.post("/v1/sessions", json=body)
    if harness == "acp:copilot-cli" and mode != "allow-all":
        assert created.status_code == 400
        assert created.json()["error"]["message"] == (
            "Copilot ACP runs Autopilot only with the permission mode Allow all: choose Allow "
            "all, or the execution mode Agent or Plan."
        )
    else:
        labels = created.raise_for_status().json()["labels"]
        assert (labels[MODE], labels[EXECUTION]) == (mode or "manual", "autopilot")


@pytest.mark.parametrize("harness", [*COPILOT, "claude-sdk", "claude-native"])
async def test_a_runners_request_cannot_choose_the_review_mode(
    policy_client: httpx.AsyncClient, policy_app: FastAPI, harness: str
) -> None:
    client = policy_client
    policy_app.state.feature_flags = resolve_feature_flags(
        {"OMNIGENT_FEATURES": "unattended_sessions"}
    )
    agent = await create_test_agent(
        client, executor={"type": "omnigent", "config": {"harness": harness}}
    )

    async def create(**fields: object) -> httpx.Response:
        return await client.post(
            "/v1/sessions",
            json={"agent_id": agent["id"], **fields},
            headers={RUNNER_TUNNEL_TOKEN_HEADER: "runner-token"},
        )

    plain = await create()
    assert not {LABEL, MODE, EXECUTION} & plain.raise_for_status().json()["labels"].keys()
    for refused in (
        {"permission_mode": "assisted"},
        {"permission_mode": "allow-all"},
        {"execution_mode": "autopilot"},
        {"labels": {LABEL: harness, MODE: "allow-all"}},
    ):
        response = await create(**refused)
        assert response.status_code == 400, refused


@pytest.mark.parametrize(
    "headers,sub_agent,for_another,enrolled",
    [
        ({}, None, False, True),
        ({ORCHESTRATION_SOURCE_HEADER: "conv_1"}, None, False, False),
        ({}, "worker", False, False),
        ({}, None, True, False),
    ],
)
def test_only_a_persons_own_top_level_session_gets_review_labels(
    headers: dict[str, str], sub_agent: str | None, for_another: bool, enrolled: bool
) -> None:
    flags = resolve_feature_flags({"OMNIGENT_FEATURES": "unattended_sessions"})
    app = FastAPI()
    app.state.feature_flags = flags
    raw = [(name.lower().encode(), value.encode()) for name, value in headers.items()]
    request = Request({"type": "http", "app": app, "headers": raw})
    body = SessionCreateRequest(
        agent_id="agent_1", permission_mode="allow-all", sub_agent_name=sub_agent
    )
    labels = unattended.create_labels(request, body, "copilot", "copilot", None, for_another)
    assert labels == ({LABEL: "copilot", MODE: "allow-all"} if enrolled else {})


@pytest.mark.parametrize("harness", ["copilot", "acp:copilot-cli"])
@pytest.mark.parametrize(
    "spec_mode,chosen,accepted",
    [
        ("manual", "manual", True),
        ("manual", "assisted", False),
        ("manual", "allow-all", False),
        ("auto", "assisted", True),
        (None, "allow-all", True),
        ("assisted", "manual", True),
        ("assisted", "assisted", True),
        ("assisted", "allow-all", False),
        ("bypassPermissions", "manual", True),
        ("bypassPermissions", "allow-all", True),
    ],
)
async def test_a_choice_cannot_loosen_the_mode_the_copilot_agent_sets(
    policy_client: httpx.AsyncClient,
    policy_app: FastAPI,
    harness: str,
    spec_mode: str | None,
    chosen: str,
    accepted: bool,
) -> None:
    policy_app.state.feature_flags = resolve_feature_flags(
        {"OMNIGENT_FEATURES": "unattended_sessions"}
    )
    config = {"harness": harness, "permission_mode": spec_mode}
    agent = await create_test_agent(policy_client, executor={"type": "omnigent", "config": config})
    response = await policy_client.post(
        "/v1/sessions", json={"agent_id": agent["id"], "permission_mode": chosen}
    )
    if accepted:
        assert response.raise_for_status().json()["labels"][MODE] == chosen
    else:
        assert response.status_code == 400
        assert "This agent doesn't allow the permission mode" in response.text


@pytest.mark.parametrize("harness", ["copilot", "acp:copilot-cli"])
@pytest.mark.parametrize("override", ["copilot", "acp:copilot-cli", "copilot-native"])
async def test_naming_a_copilot_harness_does_not_lift_the_agents_mode(
    policy_client: httpx.AsyncClient, policy_app: FastAPI, harness: str, override: str
) -> None:
    policy_app.state.feature_flags = resolve_feature_flags(
        {"OMNIGENT_FEATURES": "unattended_sessions"}
    )
    config = {"harness": harness, "permission_mode": "manual"}
    agent = await create_test_agent(policy_client, executor={"type": "omnigent", "config": config})
    response = await policy_client.post(
        "/v1/sessions",
        json={
            "agent_id": agent["id"],
            "harness_override": override,
            "permission_mode": "allow-all",
        },
    )
    assert response.status_code == 400
    assert response.json()["error"]["message"] == (
        "This agent doesn't allow the permission mode Allow all. Choose Manual."
    )


async def test_the_agents_own_mode_limits_only_copilot(
    policy_client: httpx.AsyncClient, policy_app: FastAPI
) -> None:
    """Claude SDK keeps launching in its spec's mode; the choice only rejects policy asks."""
    policy_app.state.feature_flags = resolve_feature_flags(
        {"OMNIGENT_FEATURES": "unattended_sessions"}
    )
    config = {"harness": "claude-sdk", "permission_mode": "default"}
    agent = await create_test_agent(policy_client, executor={"type": "omnigent", "config": config})
    created = await policy_client.post(
        "/v1/sessions", json={"agent_id": agent["id"], "permission_mode": "assisted"}
    )
    labels = created.raise_for_status().json()["labels"]
    assert labels[MODE] == "assisted" and review_env(labels, "claude-sdk") == {}


async def test_a_runner_request_still_cannot_skip_permission_checks(
    policy_client: httpx.AsyncClient, policy_app: FastAPI
) -> None:
    policy_app.state.feature_flags = resolve_feature_flags(
        {"OMNIGENT_FEATURES": "unattended_sessions"}
    )
    agent = await create_test_agent(
        policy_client, executor={"type": "omnigent", "config": {"harness": "claude-native"}}
    )
    for argument in ("--permission-mode=bypassPermissions", "--yolo", "--allow-all"):
        response = await policy_client.post(
            "/v1/sessions",
            json={"agent_id": agent["id"], "terminal_launch_args": [argument]},
            headers={RUNNER_TUNNEL_TOKEN_HEADER: "runner-token"},
        )
        assert response.status_code == 400, argument
        assert "cannot skip permission checks" in response.text


async def test_execution_mode_is_refused_outside_copilot(
    policy_client: httpx.AsyncClient, policy_app: FastAPI
) -> None:
    policy_app.state.feature_flags = resolve_feature_flags(
        {"OMNIGENT_FEATURES": "unattended_sessions"}
    )
    agent = await create_test_agent(
        policy_client, executor={"type": "omnigent", "config": {"harness": "claude-sdk"}}
    )
    response = await policy_client.post(
        "/v1/sessions", json={"agent_id": agent["id"], "execution_mode": "plan"}
    )
    assert response.status_code == 400


@pytest.mark.parametrize(
    "chosen,kept",
    [
        (("allow-all", None), (None, None)),
        (("allow-all", "autopilot"), (None, None)),
        # A plan still holds the agent back, so it stays, without the blanket approval.
        (("allow-all", "plan"), ("manual", "plan")),
        (("manual", None), ("manual", None)),
        (("manual", "autopilot"), ("manual", None)),
        (("assisted", "agent"), ("assisted", None)),
        (("assisted", "plan"), ("assisted", "plan")),
    ],
)
@pytest.mark.parametrize("enabled", [True, False])
def test_runner_start_keeps_only_the_strict_modes_once_the_flag_is_off(
    monkeypatch: pytest.MonkeyPatch,
    enabled: bool,
    chosen: tuple[str, str | None],
    kept: tuple[str | None, str | None],
) -> None:
    """Through the installed patch chain and the real init-payload builder."""
    from omnigent._fork import patches
    from omnigent.entities import Conversation

    patches.install()
    from omnigent.runner.session_init_protocol import (
        SESSION_INIT_PAYLOAD_KEY,
        build_runner_session_init_payload,
    )

    flags = resolve_feature_flags({"OMNIGENT_FEATURES": "unattended_sessions"} if enabled else {})
    monkeypatch.setattr("omnigent.server.feature_flags._serving_feature_flags", lambda: flags)

    def labelled(mode: str | None, execution: str | None) -> dict[str, str]:
        modes = {LABEL: "copilot", MODE: mode, EXECUTION: execution, "keep": "me"}
        return {key: value for key, value in modes.items() if value}

    labels = labelled(*chosen)
    session = Conversation(
        id="conv_1",
        created_at=1,
        updated_at=1,
        root_conversation_id="conv_1",
        agent_id="agent_1",
        labels=labels,
    )
    payload = build_runner_session_init_payload(session, server_version="1.0")
    sent = payload[SESSION_INIT_PAYLOAD_KEY]["snapshot"]["labels"]
    assert sent == labelled(*(chosen if enabled else kept))
    # The launch of a terminal reads them from the session's answer.
    from omnigent.util import session_lifecycle

    shown = session_lifecycle.labels_with_closed_status(labels, None, conversation_id="conv_1")
    assert shown == labelled(*(chosen if enabled else kept))
    assert session.labels == labelled(*chosen)


def test_a_failing_flag_provider_reads_as_off(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken() -> None:
        raise RuntimeError("provider down")

    monkeypatch.setattr("omnigent.server.feature_flags._serving_feature_flags", broken)
    assert unattended._serving_flag() is False


def test_outside_a_server_the_modes_are_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("omnigent.server.feature_flags._serving_feature_flags", None)
    labels = {MODE: "allow-all"}
    wrapped = unattended.wrap_session_init_payload(lambda session: session)
    assert wrapped(dataclasses.make_dataclass("S", ["labels"])(labels)).labels == labels


@pytest.mark.parametrize(
    "harness,mode",
    [
        ("claude-native", "auto"),
        ("codex-native", "approve-for-me"),
        ("claude-sdk", "assisted"),
        ("codex", "assisted"),
        ("copilot", "assisted"),
        ("acp:copilot-cli", "assisted"),
    ],
)
@pytest.mark.parametrize("watched", [True, False])
async def test_a_person_who_is_watching_gets_the_card(
    policy_client: httpx.AsyncClient,
    policy_app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
    harness: str,
    mode: str,
    watched: bool,
) -> None:
    client = policy_client
    policy_app.state.feature_flags = resolve_feature_flags(
        {"OMNIGENT_FEATURES": "unattended_sessions"}
    )
    agent = await create_test_agent(
        client, executor={"type": "omnigent", "config": {"harness": harness}}
    )
    created = await client.post(
        "/v1/sessions", json={"agent_id": agent["id"], "permission_mode": mode}
    )
    session_id = created.raise_for_status().json()["id"]
    path = f"/v1/sessions/{session_id}/policies"
    policy = await client.post(
        path,
        json={
            "name": "guard",
            "type": "python",
            "handler": "omnigent.policies.builtins.orchestration.blast_radius",
            "factory_params": {"gate_pushes": True},
        },
    )
    policy.raise_for_status()
    gate = AsyncMock(return_value=False)
    stream = Mock()
    monkeypatch.setattr(unattended, "_person_streams", {session_id: [PERSON]} if watched else {})
    monkeypatch.setattr(routes_hooks, "_hold_native_ask_gate", gate)
    monkeypatch.setattr(helpers, "session_stream", stream)
    await client.post(
        f"{path}/evaluate", json=policy_tool_call_request("PowerShell", {"command": "& $tool"})
    )
    assert bool(gate.await_count) is watched


@pytest.mark.parametrize(
    "harness,mode,watched",
    [
        ("claude-sdk", None, False),
        ("claude-native", "default", False),
        ("copilot", "manual", False),
        ("copilot", "manual", True),
    ],
)
async def test_a_scheduled_runs_question_is_refused_unless_a_person_watches(
    policy_client: httpx.AsyncClient,
    policy_app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
    harness: str,
    mode: str | None,
    watched: bool,
) -> None:
    """Whatever its review mode, on the native hook and on an MCP call."""
    from omnigent.runtime import get_conversation_store

    client = policy_client
    policy_app.state.feature_flags = resolve_feature_flags(
        {"OMNIGENT_FEATURES": "unattended_sessions"}
    )
    agent = await create_test_agent(
        client, executor={"type": "omnigent", "config": {"harness": harness}}
    )
    body = {"agent_id": agent["id"], **({"permission_mode": mode} if mode else {})}
    created = await client.post("/v1/sessions", json=body)
    session_id = created.raise_for_status().json()["id"]
    get_conversation_store().update_scheduled_run_label(session_id, "run_1", action="begin")
    path = f"/v1/sessions/{session_id}/policies"
    policy = await client.post(
        path,
        json={
            "name": "guard",
            "type": "python",
            "handler": "omnigent.policies.builtins.orchestration.blast_radius",
            "factory_params": {"gate_pushes": True},
        },
    )
    policy.raise_for_status()
    gate = AsyncMock(return_value=False)
    stream = Mock()
    monkeypatch.setattr(unattended, "_person_streams", {session_id: [PERSON]} if watched else {})
    monkeypatch.setattr(routes_hooks, "_hold_native_ask_gate", gate)
    monkeypatch.setattr(helpers, "session_stream", stream)
    monkeypatch.setattr(orchestration, "_pending_policy_ask_writes", {})

    arguments = {"command": "Remove-Item -Recurse x"}
    evaluated = await client.post(
        f"{path}/evaluate", json=policy_tool_call_request("PowerShell", arguments)
    )
    assert bool(gate.await_count) is watched
    called = await client.post(
        f"/v1/sessions/{session_id}/mcp",
        json={
            "jsonrpc": "2.0",
            "method": "tools/call",
            "id": 1,
            "params": {"name": "PowerShell", "arguments": arguments},
        },
    )
    answer = called.raise_for_status().json()
    assert bool(orchestration._pending_policy_ask_writes) is watched
    assert ("error" in answer) is not watched
    if watched:
        return
    # The agent gets the policy's reason as the call's answer, so its final reply can say it.
    verdict = evaluated.raise_for_status().json()
    assert verdict["result"] == "POLICY_ACTION_DENY"
    assert verdict["reason"] == answer["error"]["message"]
    assert verdict["reason"] in stream.publish.call_args.args[1]["reason"]


# What a refused question says; no policy blocked it and no approval would help.
_NOBODY = "Nobody is watching this session, so the question was answered no."
_CARD = {
    "type": "response.elicitation_request",
    "elicitation_id": "elicit_own",
    "params": {"content_preview": 'git status({"command": "git status"})', "phase": "tool_call"},
}


async def _own_question(
    monkeypatch: pytest.MonkeyPatch,
    *,
    flag: bool = True,
    watched: bool = False,
    run: bool = True,
) -> tuple[bool, Mock, AsyncMock]:
    """Settle an agent's own card of a session; return the answer, the stream and the verdict."""
    from omnigent.server import feature_flags

    flags = resolve_feature_flags({"OMNIGENT_FEATURES": "unattended_sessions" if flag else ""})
    monkeypatch.setattr(feature_flags, "_serving_feature_flags", lambda: flags)
    monkeypatch.setattr(unattended, "_person_streams", {"conv_1": [PERSON]} if watched else {})
    stream, resolve = Mock(), AsyncMock()
    monkeypatch.setattr(helpers, "session_stream", stream)
    monkeypatch.setattr(orchestration, "_resolve_elicitation", resolve)
    labels = {SCHEDULED_TASK_RUN_LABEL_KEY: "run_1"} if run else {}
    session = Mock(id="conv_1", root_conversation_id="conv_1", labels=labels)
    monkeypatch.setattr(
        "omnigent.runtime.get_conversation_store",
        lambda: Mock(get_conversation=Mock(return_value=None)),
    )
    store = Mock(get_conversation=Mock(return_value=session))
    refused = await unattended.refuse_unwatched_question("conv_1", _CARD, store)
    await asyncio.gather(*unattended._card_watchers)
    return refused, stream, resolve


async def test_an_agents_own_question_is_answered_no_in_an_unwatched_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    refused, stream, resolve = await _own_question(monkeypatch)

    assert refused
    denied = stream.publish.call_args.args[1]
    assert denied["type"] == "response.policy_denied"
    assert denied["reason"] == _NOBODY
    assert resolve.await_args.args[:2] == (
        "conv_1",
        {
            "elicitation_id": "elicit_own",
            "action": "cancel",
            "content": {"unattended_rejection": _NOBODY},
        },
    )


@pytest.mark.parametrize("case", [{"flag": False}, {"run": False}], ids=["flag-off", "manual"])
async def test_an_agents_own_question_is_left_to_its_card(
    monkeypatch: pytest.MonkeyPatch, case: dict[str, bool]
) -> None:
    refused, stream, resolve = await _own_question(monkeypatch, **case)

    assert not refused
    stream.publish.assert_not_called()
    resolve.assert_not_awaited()


@pytest.mark.parametrize("left", [True, False], ids=["person-leaves", "card-answered"])
async def test_a_watched_question_ends_only_after_the_person_left(
    monkeypatch: pytest.MonkeyPatch, left: bool
) -> None:
    async def until_unwatched(session_id: str, is_open: object) -> bool:
        return left

    monkeypatch.setattr(unattended, "_until_unwatched", until_unwatched)

    refused, _stream, resolve = await _own_question(monkeypatch, watched=True)

    assert not refused
    assert resolve.await_count == left


@pytest.mark.parametrize(
    "action,content,told",
    [
        ("cancel", {"unattended_rejection": _NOBODY}, True),
        ("cancel", None, False),
        # A person's own refusal carries no reason of the server's.
        ("decline", {"unattended_rejection": _NOBODY}, False),
    ],
)
async def test_an_acp_agent_is_told_why_the_server_answered(
    action: str, content: dict[str, str] | None, told: bool
) -> None:
    from omnigent.inner.acp_executor import AcpExecutor
    from omnigent.inner.acp_policy_feedback import note_elicitation_answer
    from omnigent.server.schemas import ElicitationResult

    params = {"options": [{"optionId": "no", "kind": "reject_once"}]}
    note_elicitation_answer(ElicitationResult(action=action, content=content))
    outcome = AcpExecutor._permission_outcome(params, allow=False)

    assert (outcome.get("_meta") == {"ai.omnigent/policyFeedback": _NOBODY}) is told
    assert outcome["outcome"] == {"outcome": "selected", "optionId": "no"}
    # Used once: the next request of the agent says nothing by itself.
    assert "_meta" not in AcpExecutor._permission_outcome(params, allow=False)


@pytest.mark.parametrize("late", [0, 0.15], ids=["at-once", "slow-runner"])
async def test_an_mcp_servers_form_in_an_unwatched_run_is_answered_no_without_a_card(
    policy_client: httpx.AsyncClient,
    policy_app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
    late: float,
) -> None:
    """The runner waits for the answer only once it has read the server's reply."""
    from omnigent.runner import pending_approvals
    from omnigent.runtime import get_conversation_store, pending_elicitations
    from omnigent.server import feature_flags

    client = policy_client
    flags = resolve_feature_flags({"OMNIGENT_FEATURES": "unattended_sessions"})
    policy_app.state.feature_flags = flags
    monkeypatch.setattr(feature_flags, "_serving_feature_flags", lambda: flags)
    monkeypatch.setattr(unattended, "_person_streams", {})
    monkeypatch.setattr(unattended, "_FORM_ANSWER_DELAYS", (0.01, 0.05, 0.1, 0.5, 1))
    refusals = Mock(wraps=unattended._publish_refused_question)
    monkeypatch.setattr(unattended, "_publish_refused_question", refusals)
    sent: list[dict[str, Any]] = []

    async def to_runner(_session_id: str, data: dict[str, Any], _router: object) -> None:
        sent.append(data)
        pending_approvals.resolve(data["elicitation_id"], data["action"] == "accept")

    monkeypatch.setattr(helpers, "_forward_approval_to_runner", to_runner)
    agent = await create_test_agent(client)
    created = await client.post("/v1/sessions", json={"agent_id": agent["id"]})
    session_id = created.raise_for_status().json()["id"]
    get_conversation_store().update_scheduled_run_label(session_id, "run_1", action="begin")

    response = await client.post(
        f"/v1/sessions/{session_id}/events",
        json={"type": "mcp_elicitation", "data": {"message": "Which one?"}},
    )
    elicitation_id = response.raise_for_status().json()["elicitation_id"]
    assert pending_elicitations.lookup(elicitation_id, conversation_id=session_id) is None
    await asyncio.sleep(late)
    async with asyncio.timeout(5):  # the wait's own limit is a day
        verdict = await pending_approvals.wait_for_user_verdict(
            elicitation_id=elicitation_id, conversation_id=session_id, publish_event=Mock()
        )
    await asyncio.gather(*unattended._card_watchers)

    assert not verdict.approved
    assert {(each["elicitation_id"], each["action"]) for each in sent} == {
        (elicitation_id, "cancel")
    }
    assert refusals.call_count == 1


@pytest.mark.parametrize("afterwards", [None, "resp_2"], ids=["turn-ended", "next-turn"])
async def test_a_repeated_no_never_reaches_the_next_turn(
    monkeypatch: pytest.MonkeyPatch, afterwards: str | None
) -> None:
    """There, before the harness process is up, it would mark the new turn as failed."""
    turns = {"conv_1": "resp_1"}
    monkeypatch.setattr(common, "_session_active_response_cache", turns)
    monkeypatch.setattr(unattended, "_serving_flag", lambda: True)
    monkeypatch.setattr(unattended, "_automatic_mode", lambda _session: "scheduled run")
    monkeypatch.setattr(unattended, "_is_watched", lambda _session_id: False)
    monkeypatch.setattr(unattended, "_publish_refused_question", Mock())
    monkeypatch.setattr(unattended, "_FORM_ANSWER_DELAYS", (0, 0, 0, 0))
    sent: list[str] = []

    async def to_runner(session_id: str, _data: dict[str, Any], _router: object) -> None:
        sent.append(session_id)
        if len(sent) == 2:
            turns.pop(session_id)
            if afterwards:
                turns[session_id] = afterwards

    monkeypatch.setattr(helpers, "_forward_approval_to_runner", to_runner)

    assert await unattended.refuse_unwatched_question(
        "conv_1", {"elicitation_id": "elicit_1"}, Mock(), registers_later=True
    )
    await asyncio.gather(*unattended._card_watchers)

    assert len(sent) == 2


def _refused(session: Conversation) -> bool:
    """Whether a question of *session* is refused now instead of shown as a card."""
    from omnigent.runtime.tool_events import PolicyAsk

    flags = resolve_feature_flags({"OMNIGENT_FEATURES": "unattended_sessions"})
    ask = PolicyAsk(session, flags, "PowerShell", "tool_call", None)
    return unattended._UnattendedDisposition().disposition(ask) is not None


class _Stream:
    """A request stand-in for the live event stream."""

    def __init__(self, headers: dict[str, str], app: FastAPI | None = None) -> None:
        self.headers = Headers(headers)
        self.app = app

    async def is_disconnected(self) -> bool:
        return False

    async def receive(self) -> dict[str, str]:
        await asyncio.Event().wait()
        raise AssertionError("a connected client never disconnects")


@pytest.mark.parametrize(
    "headers,person",
    [
        ({"user-agent": "Mozilla/5.0 (Windows NT 10.0) Chrome/130"}, True),
        ({"user-agent": "Mozilla/5.0 Electron/33"}, True),
        ({"x-omnigent-client": "ios"}, True),
        ({"user-agent": "omnigent-cli/0.26 python-httpx/0.28"}, False),
        # The interactive REPL says so; the same CLI User-Agent without it is a script.
        ({"user-agent": "omnigent-cli/0.26 python-httpx/0.28", "x-omnigent-viewer": "repl"}, True),
        (
            {"user-agent": "omnigent-cli/0.26 python-httpx/0.28", "x-omnigent-viewer": "other"},
            False,
        ),
        ({"user-agent": "omnigent-runner/0.26 python-httpx/0.28"}, False),
        ({"user-agent": "python-httpx/0.28"}, False),
        ({"user-agent": "Mozilla/5.0", "x-omnigent-client": "runner"}, False),
        # An agent's tool that opens the stream through its runner, whatever client it names.
        ({"user-agent": "Mozilla/5.0", RUNNER_TUNNEL_TOKEN_HEADER: "token"}, False),
        ({"x-omnigent-viewer": "repl", ORCHESTRATION_SOURCE_HEADER: "conv_1"}, False),
        ({}, False),
    ],
)
async def test_only_a_stream_of_a_person_counts_as_a_person_watching(
    headers: dict[str, str], person: bool
) -> None:
    from omnigent._fork import patches
    from omnigent.runtime import session_stream

    patches.install()
    from omnigent.server.routes.sessions import _stream_live_events

    session_stream._subscribers.clear()
    unattended._person_streams.clear()
    first = _stream_live_events(_Stream(headers), "conv_viewers")  # type: ignore[arg-type]
    second = _stream_live_events(_Stream(headers), "conv_viewers")  # type: ignore[arg-type]
    for stream in (first, second):
        await anext(stream)
    assert len(unattended._person_streams.get("conv_viewers", ())) == (2 if person else 0)
    await first.aclose()
    assert len(unattended._person_streams.get("conv_viewers", ())) == (1 if person else 0)
    await second.aclose()
    assert unattended._person_streams == {}


@pytest.mark.parametrize(
    "viewer,level,level_later,counts",
    [
        ("reader@example.com", LEVEL_READ, LEVEL_READ, False),
        ("editor@example.com", LEVEL_EDIT, LEVEL_EDIT, True),
        ("owner@example.com", LEVEL_OWNER, LEVEL_OWNER, True),
        ("admin@example.com", None, None, True),
        ("stranger@example.com", None, None, False),
        ("machine@example.com", LEVEL_EDIT, LEVEL_EDIT, False),
        # A server without sign-in, and the user of a local one, pass no viewer.
        (None, None, None, True),
        # The access changes while the session stays open; only the current level counts.
        ("upgraded@example.com", LEVEL_READ, LEVEL_EDIT, True),
        ("downgraded@example.com", LEVEL_EDIT, LEVEL_READ, False),
        ("revoked@example.com", LEVEL_EDIT, None, False),
    ],
)
async def test_only_a_viewer_who_may_resolve_the_card_counts_as_watching(
    auth_app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
    viewer: str | None,
    level: int | None,
    level_later: int | None,
    counts: bool,
) -> None:
    from omnigent._fork import patches
    from omnigent.runtime import get_conversation_store

    patches.install()
    from omnigent.server.routes.sessions import _stream_live_events

    monkeypatch.setenv("OMNIGENT_MACHINE_SUB", "machine@example.com")
    monkeypatch.setattr(unattended, "_person_streams", {})
    session = get_conversation_store().create_conversation(
        labels={SCHEDULED_TASK_RUN_LABEL_KEY: "run_1"}
    )
    session_id = session.id
    permissions = auth_app.state.permission_store
    if viewer:
        permissions.ensure_user(viewer, is_admin=viewer.startswith("admin"))
    if level:
        permissions.grant(viewer, session_id, level)
    request = _Stream({"user-agent": "Mozilla/5.0 (Windows NT 10.0) Chrome/130"}, auth_app)

    stream = _stream_live_events(
        request,  # type: ignore[arg-type]
        session_id,
        viewer_user_id=viewer,
        presence_root_id=session_id,
    )
    await anext(stream)
    if level_later:
        permissions.grant(viewer, session_id, level_later)
    elif level:
        permissions.revoke(viewer, session_id)
    assert _refused(session) is not counts
    await stream.aclose()
    assert unattended._person_streams == {}


@pytest.mark.parametrize(
    "labels,enabled,bound",
    [
        ({LABEL: "copilot", MODE: "assisted"}, True, 780),
        ({LABEL: "acp:copilot-cli", MODE: "allow-all", EXECUTION: "agent"}, True, 780),
        ({LABEL: "copilot-native", MODE: "assisted"}, True, 780),
        ({LABEL: "copilot-native", MODE: "manual"}, True, None),
        ({LABEL: "copilot", MODE: "manual"}, True, None),
        ({LABEL: "acp:copilot-cli", MODE: "manual", EXECUTION: "agent"}, True, None),
        ({LABEL: "copilot", MODE: "manual", EXECUTION: "plan"}, True, 780),
        ({LABEL: "acp:copilot-cli", MODE: "manual", EXECUTION: "autopilot"}, True, 780),
        ({LABEL: "claude-sdk", MODE: "assisted"}, True, None),
        ({LABEL: "claude-native"}, True, None),
        ({}, True, None),
        # A session that runs when the flag goes off keeps the gate it started with.
        ({LABEL: "copilot", MODE: "assisted"}, False, 780),
        ({LABEL: "copilot", MODE: "allow-all", EXECUTION: "plan"}, False, 780),
        ({LABEL: "copilot", MODE: "allow-all", EXECUTION: "agent"}, False, 780),
        ({LABEL: "copilot", MODE: "manual", EXECUTION: "autopilot"}, False, 780),
    ],
)
def test_a_card_is_bounded_by_the_gate_that_guards_the_session(
    monkeypatch: pytest.MonkeyPatch, labels: dict[str, str], enabled: bool, bound: float | None
) -> None:
    monkeypatch.setattr(unattended, "_serving_flag", lambda: enabled)
    assert unattended.gate_wait(labels) == bound


@pytest.mark.parametrize(
    "labels,phase,approved",
    [
        ({LABEL: "copilot", MODE: "assisted"}, Phase.TOOL_CALL, False),
        ({LABEL: "copilot", MODE: "assisted"}, Phase.REQUEST, True),
        ({LABEL: "claude-sdk", MODE: "assisted"}, Phase.TOOL_CALL, True),
    ],
)
async def test_a_card_the_gate_guards_is_held_only_until_the_gate_gives_up(
    monkeypatch: pytest.MonkeyPatch, labels: dict[str, str], phase: Phase, approved: bool
) -> None:
    from omnigent.inner import acp_copilot_policy_hook

    monkeypatch.setattr(unattended, "_serving_flag", lambda: True)
    # The bound is the gate's limit less a minute: 0.05 s here.
    monkeypatch.setattr(acp_copilot_policy_hook, "GATE_REVIEW_SECONDS", 60.05)

    async def person_accepts_late(request: object, **kwargs: object) -> bool:
        await asyncio.sleep(0.3)
        return True

    store = Mock()
    store.get_labels.return_value = labels
    hold = unattended._bound_ask_hold(person_accepts_late, None)
    app = Mock()
    app.state.feature_flags = resolve_feature_flags({})
    result = PolicyResult(action=PolicyAction.ASK, reason="Approve?")
    held = hold(
        Mock(app=app), session_id="conv_1", phase=phase, conversation_store=store, result=result
    )
    assert await held is approved
    # Only the label keys the bound needs are read, and only for a tool call.
    assert store.get_labels.call_args_list == (
        [call("conv_1", (LABEL, MODE, EXECUTION))] if phase == Phase.TOOL_CALL else []
    )
    # The session is read for a request's card, and to clear an expired card on its parents.
    assert store.get_conversation.called is (phase == Phase.REQUEST or not approved)


async def test_a_timeout_of_the_hold_itself_is_not_taken_for_the_bound(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(unattended, "_serving_flag", lambda: True)

    async def broken(request: object, **kwargs: object) -> bool:
        raise TimeoutError

    store = Mock()
    store.get_labels.return_value = {LABEL: "copilot", MODE: "assisted"}
    hold = unattended._bound_ask_hold(broken, None)
    with pytest.raises(TimeoutError):
        await hold(None, session_id="conv_1", phase=Phase.TOOL_CALL, conversation_store=store)


@pytest.mark.parametrize(
    "config,chosen",
    [
        ({"harness": "copilot"}, {"permission_mode": "allow-all"}),
        # No review labels: the gate comes from the agent's own setting.
        ({"harness": "copilot", "permission_mode": "assisted"}, {}),
    ],
    ids=["picked", "the agent's own"],
)
async def test_a_card_the_gate_gave_up_on_expires_and_a_late_accept_applies_nothing(
    policy_client: httpx.AsyncClient,
    policy_app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
    config: dict[str, str],
    chosen: dict[str, str],
) -> None:
    """The real hold: no person answers, the card ends with the gate, the call is denied."""
    from omnigent._fork import patches
    from omnigent.inner import acp_copilot_policy_hook
    from omnigent.runtime import session_stream

    patches.install()
    flags = resolve_feature_flags({"OMNIGENT_FEATURES": "unattended_sessions"})
    policy_app.state.feature_flags = flags
    monkeypatch.setattr("omnigent.server.feature_flags._serving_feature_flags", lambda: flags)
    monkeypatch.setattr(acp_copilot_policy_hook, "GATE_REVIEW_SECONDS", 60.2)
    agent = await create_test_agent(policy_client, executor={"type": "omnigent", "config": config})
    created = await policy_client.post("/v1/sessions", json={"agent_id": agent["id"], **chosen})
    session_id = created.raise_for_status().json()["id"]
    path = f"/v1/sessions/{session_id}/policies"
    await policy_client.post(
        path,
        json={
            "name": "guard",
            "type": "python",
            "handler": "omnigent.policies.builtins.orchestration.blast_radius",
            "factory_params": {"gate_pushes": True},
        },
    )
    monkeypatch.setattr(unattended, "_person_streams", {session_id: [PERSON]})
    published: list[dict[str, Any]] = []
    monkeypatch.setattr(
        session_stream, "publish", lambda _session_id, event: published.append(event)
    )
    # The policy's own limit is a day: only the gate's bound ends the wait within the test.
    response = await asyncio.wait_for(
        policy_client.post(
            f"{path}/evaluate",
            json=policy_tool_call_request("PowerShell", {"command": "Remove-Item -Recurse x"}),
        ),
        timeout=20,
    )
    assert response.raise_for_status().json()["result"] == "POLICY_ACTION_DENY"
    assert not orchestration._harness_parked_elicitations
    # The card is gone with the answer, not only after upstream's grace for a hook's retry.
    assert [e["reason"] for e in published if e["type"] == "response.elicitation_resolved"] == [
        "unanswered"
    ]


@pytest.mark.parametrize("stays", [True, False])
async def test_the_card_of_an_automatic_session_ends_after_the_last_person_left(
    policy_client: httpx.AsyncClient,
    policy_app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
    stays: bool,
) -> None:
    policy_app.state.feature_flags = resolve_feature_flags(
        {"OMNIGENT_FEATURES": "unattended_sessions"}
    )
    monkeypatch.setattr(unattended, "UNWATCHED_CARD_SECONDS", 0.2)
    monkeypatch.setattr(unattended, "_WATCH_INTERVAL_SECONDS", 0.02)
    agent = await create_test_agent(
        policy_client, executor={"type": "omnigent", "config": {"harness": "claude-native"}}
    )
    created = await policy_client.post(
        "/v1/sessions", json={"agent_id": agent["id"], "permission_mode": "auto"}
    )
    session_id = created.raise_for_status().json()["id"]
    path = f"/v1/sessions/{session_id}/policies"
    policy = await policy_client.post(
        path,
        json={
            "name": "guard",
            "type": "python",
            "handler": "omnigent.policies.builtins.orchestration.blast_radius",
            "factory_params": {"gate_pushes": True},
        },
    )
    policy.raise_for_status()
    watching = {session_id: [PERSON]}
    monkeypatch.setattr(unattended, "_person_streams", watching)
    evaluation = asyncio.create_task(
        policy_client.post(
            f"{path}/evaluate",
            json=policy_tool_call_request("PowerShell", {"command": "Remove-Item -Recurse x"}),
        )
    )
    async with asyncio.timeout(20):
        while not orchestration._harness_parked_elicitations:
            await asyncio.sleep(0.02)
    if stays:
        await asyncio.sleep(0.6)
        assert not evaluation.done()
    watching.clear()
    response = await asyncio.wait_for(evaluation, timeout=20)
    assert response.raise_for_status().json()["result"] == "POLICY_ACTION_DENY"
    assert not orchestration._harness_parked_elicitations


@pytest.mark.parametrize("asks", ["policy", "terminal"])
@pytest.mark.parametrize("gap", ["answered", "other-question", "unanswered"])
async def test_an_answer_given_while_the_hooks_poll_is_broken_reaches_the_hook(
    policy_client: httpx.AsyncClient,
    policy_app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
    asks: str,
    gap: str,
) -> None:
    """The person answers, leaves, and only then the hook asks again under the same id."""
    from omnigent.runtime import get_conversation_store, pending_elicitations, session_stream

    flags = resolve_feature_flags({"OMNIGENT_FEATURES": "unattended_sessions"})
    policy_app.state.feature_flags = flags
    monkeypatch.setattr(unattended, "UNWATCHED_CARD_SECONDS", 0.3)
    monkeypatch.setattr(unattended, "_WATCH_INTERVAL_SECONDS", 0.02)
    published: list[dict[str, Any]] = []
    publish = session_stream.publish
    monkeypatch.setattr(
        session_stream,
        "publish",
        lambda session_id, event: (published.append(event), publish(session_id, event))[1],
    )
    agent = await create_test_agent(
        policy_client, executor={"type": "omnigent", "config": {"harness": "claude-native"}}
    )
    created = await policy_client.post("/v1/sessions", json={"agent_id": agent["id"]})
    session_id = created.raise_for_status().json()["id"]
    get_conversation_store().update_scheduled_run_label(session_id, "run_1", action="begin")
    path = f"/v1/sessions/{session_id}"
    policy = await policy_client.post(
        f"{path}/policies",
        json={
            "name": "guard",
            "type": "python",
            "handler": "omnigent.policies.builtins.orchestration.blast_radius",
            "factory_params": {"gate_pushes": True},
        },
    )
    policy.raise_for_status()
    kind, route = {
        "policy": ("evaluate", "policies/evaluate"),
        "terminal": ("claude", "hooks/permission-request"),
    }[asks]
    elicitation_id = f"elicit_{kind}_" + "0" * 32

    async def ask(command: str) -> httpx.Response:
        call = {"tool_name": "Bash", "tool_input": {"command": command}}
        if asks == "policy":
            call = policy_tool_call_request("Bash", {"command": command})
        body = {**call, "_omnigent_elicitation_id": elicitation_id}
        return await policy_client.post(f"{path}/{route}", json=body)

    watching = {session_id: [PERSON]}
    monkeypatch.setattr(unattended, "_person_streams", watching)
    broken = asyncio.create_task(ask("git push origin a"))
    async with asyncio.timeout(20):
        while not orchestration._harness_parked_elicitations:
            await asyncio.sleep(0.02)
    broken.cancel()
    await asyncio.gather(broken, return_exceptions=True)
    assert pending_elicitations.lookup(elicitation_id, conversation_id=session_id)
    if gap != "unanswered":
        verdict = await policy_client.post(
            f"{path}/elicitations/{elicitation_id}/resolve", json={"action": "accept"}
        )
        assert verdict.status_code == 202, verdict.text
    watching.clear()
    published.clear()

    command = "git push origin b" if gap == "other-question" else "git push origin a"
    answer = (await asyncio.wait_for(ask(command), timeout=20)).raise_for_status().json()

    if asks == "policy":
        allowed = answer["result"] == "POLICY_ACTION_ALLOW"
    else:
        allowed = answer["hookSpecificOutput"]["decision"]["behavior"] == "allow"
    assert allowed is (gap == "answered")
    # An answer to another question counts for nothing: the new one gets a card of its own.
    cards = [event for event in published if event["type"] == "response.elicitation_request"]
    assert bool(cards) is (gap == "other-question")
    # Nobody can click any more on a card whose hook was told "no".
    assert pending_elicitations.lookup(elicitation_id, conversation_id=session_id) is None
    if gap != "answered":
        assert "unanswered" in [event.get("reason") for event in published]


_COPILOT_ASKS = [
    (
        "permission-request",
        {
            "tool_name": "bash",
            "tool_input": {"command": "ls"},
            "_omnigent_elicitation_id": "elicit_copilot_" + "0" * 32,
        },
    ),
    (
        "native-permission-request",
        {
            "elicitation_id": "elicit_copilot_plan_" + "0" * 32,
            "message": "Approve the plan?",
            "operation_type": "plan",
            "policy_name": "copilot_native_plan",
        },
    ),
]


@pytest.mark.parametrize("route,question", _COPILOT_ASKS, ids=["call", "plan"])
@pytest.mark.parametrize(
    "mode,scheduled,watched,waits",
    [
        # Nobody is there: the hook gets its empty answer at once and refuses the call.
        ("manual", True, False, 0.0),
        ("assisted", False, False, 0.0),
        # The card ends once the last person has left.
        ("manual", True, True, 0.3),
        # The other Copilots' limit for a card in a mode that goes on without a person.
        ("allow-all", False, True, 1.0),
        # A session a person runs by hand waits for them.
        ("manual", False, False, None),
        (None, False, False, None),
    ],
)
async def test_native_copilots_own_question_does_not_wait_for_nobody(
    policy_client: httpx.AsyncClient,
    policy_app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
    route: str,
    question: dict[str, Any],
    mode: str | None,
    scheduled: bool,
    watched: bool,
    waits: float | None,
) -> None:
    from omnigent.inner import acp_copilot_policy_hook
    from omnigent.runtime import get_conversation_store

    flags = resolve_feature_flags({"OMNIGENT_FEATURES": "unattended_sessions"})
    policy_app.state.feature_flags = flags
    monkeypatch.setattr("omnigent.server.feature_flags._serving_feature_flags", lambda: flags)
    monkeypatch.setattr(unattended, "UNWATCHED_CARD_SECONDS", 0.3)
    monkeypatch.setattr(unattended, "_WATCH_INTERVAL_SECONDS", 0.02)
    monkeypatch.setattr(acp_copilot_policy_hook, "GATE_REVIEW_SECONDS", 61.0)
    agent = await create_test_agent(
        policy_client, executor={"type": "omnigent", "config": {"harness": "copilot-native"}}
    )
    body = {"agent_id": agent["id"], **({"permission_mode": mode} if mode else {})}
    created = await policy_client.post("/v1/sessions", json=body)
    session_id = created.raise_for_status().json()["id"]
    if scheduled:
        get_conversation_store().update_scheduled_run_label(session_id, "run_1", action="begin")
    watching = {session_id: [PERSON]} if watched else {}
    monkeypatch.setattr(unattended, "_person_streams", watching)
    started = asyncio.get_running_loop().time()
    asked = asyncio.create_task(
        policy_client.post(f"/v1/sessions/{session_id}/hooks/{route}", json=question)
    )
    if waits != 0.0:
        async with asyncio.timeout(20):
            while not orchestration._harness_parked_elicitations:
                await asyncio.sleep(0.02)
        watching.clear()
    if waits is None:
        await asyncio.sleep(1.5)  # custom-lint: disable=sleep-then-assert -- outlast the limits
        assert not asked.done()
        elicitation_id = question.get("elicitation_id") or question["_omnigent_elicitation_id"]
        resolved = await policy_client.post(
            f"/v1/sessions/{session_id}/events",
            json={
                "type": "approval",
                "data": {"elicitation_id": elicitation_id, "action": "accept"},
            },
        )
        assert resolved.status_code == 202, resolved.text
    answer = await asyncio.wait_for(asked, timeout=20)
    assert answer.status_code == 200, answer.text
    assert bool(answer.content) is (waits is None)
    if waits is not None:
        assert asyncio.get_running_loop().time() - started >= waits


def _claude_decision(answer: dict[str, Any]) -> dict[str, Any]:
    return {"hookSpecificOutput": {"hookEventName": "PermissionRequest", "decision": answer}}


_CLAUDE_NO = _claude_decision({"behavior": "deny", "message": _NOBODY})
_QUESTION = {"question": "Which one?", "options": [{"label": "A"}, {"label": "B"}]}
# Each terminal's own question: its hook, what it sends, the answer "no" and the banner's tool.
_TERMINAL_ASKS = {
    "claude-call": (
        "claude-native",
        "permission-request",
        {"tool_name": "Bash", "tool_input": {"command": "ls"}},
        _CLAUDE_NO,
        "Bash",
    ),
    "claude-question": (
        "claude-native",
        "permission-request",
        {"tool_name": "AskUserQuestion", "tool_input": {"questions": [_QUESTION]}},
        _CLAUDE_NO,
        "AskUserQuestion",
    ),
    "claude-form": (
        "claude-native",
        "claude-elicitation",
        {"message": "Which one?", "requested_schema": {"type": "object", "properties": {}}},
        {"hookSpecificOutput": {"hookEventName": "Elicitation", "action": "cancel"}},
        "question",
    ),
    # "decline", not "cancel", which would also end the turn.
    "codex-call": (
        "codex-native",
        "codex-elicitation-request",
        {
            "id": 1,
            "method": "item/commandExecution/requestApproval",
            "params": {"command": "echo (a)"},
        },
        {"decision": "decline"},
        "question",
    ),
    "codex-question": (
        "codex-native",
        "codex-elicitation-request",
        {
            "id": 2,
            "method": "item/tool/requestUserInput",
            "params": {"questions": [{"id": "which", **_QUESTION}]},
        },
        {"answers": {}},
        "question",
    ),
    "codex-form": (
        "codex-native",
        "codex-elicitation-request",
        {
            "id": 3,
            "method": "mcpServer/elicitation/request",
            "params": {"mode": "form", "message": "Which one?", "requestedSchema": {}},
        },
        {"action": "decline", "content": None, "_meta": None},
        "question",
    ),
}


@pytest.mark.parametrize("ask", _TERMINAL_ASKS)
@pytest.mark.parametrize(
    "case",
    [
        "unwatched",
        "person-leaves",
        "watched",
        "flag-off",
        "by-hand",
        # A person started it in the mode that reviews by itself; they still answer its questions.
        "auto-review-closed",
        "auto-review-person-leaves",
    ],
)
async def test_a_terminals_own_question_does_not_wait_for_nobody(
    policy_client: httpx.AsyncClient,
    policy_app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
    ask: str,
    case: str,
) -> None:
    from omnigent.runtime import get_conversation_store, session_stream

    harness, route, question, refusal, tool = _TERMINAL_ASKS[ask]
    flags = resolve_feature_flags(
        {"OMNIGENT_FEATURES": "" if case == "flag-off" else "unattended_sessions"}
    )
    policy_app.state.feature_flags = flags
    monkeypatch.setattr("omnigent.server.feature_flags._serving_feature_flags", lambda: flags)
    monkeypatch.setattr(unattended, "UNWATCHED_CARD_SECONDS", 0.3)
    monkeypatch.setattr(unattended, "_WATCH_INTERVAL_SECONDS", 0.02)
    interrupt = AsyncMock()
    monkeypatch.setattr(routes_hooks, "_forward_session_change_to_runner", interrupt)
    published: list[dict[str, Any]] = []
    publish = session_stream.publish
    monkeypatch.setattr(
        session_stream,
        "publish",
        lambda session_id, event: (published.append(event), publish(session_id, event))[1],
    )
    agent = await create_test_agent(
        policy_client, executor={"type": "omnigent", "config": {"harness": harness}}
    )
    auto_review = case.startswith("auto-review")
    review = {"claude-native": "auto", "codex-native": "approve-for-me"}[harness]
    created = await policy_client.post(
        "/v1/sessions",
        json={"agent_id": agent["id"], **({"permission_mode": review} if auto_review else {})},
    )
    session_id = created.raise_for_status().json()["id"]
    if auto_review:
        session = get_conversation_store().get_conversation(session_id)
        assert session is not None
        assert unattended._automatic_mode(session) == review
    elif case != "by-hand":
        get_conversation_store().update_scheduled_run_label(session_id, "run_1", action="begin")
    seen = case in ("person-leaves", "watched", "auto-review-person-leaves")
    watching = {session_id: [PERSON]} if seen else {}
    monkeypatch.setattr(unattended, "_person_streams", watching)

    asked = asyncio.create_task(
        policy_client.post(f"/v1/sessions/{session_id}/hooks/{route}", json=question)
    )
    refused = case in ("unwatched", "person-leaves")
    if case != "unwatched":
        async with asyncio.timeout(20):
            while not orchestration._harness_parked_elicitations:
                await asyncio.sleep(0.02)
    if case.endswith("person-leaves"):
        watching.clear()
    if not refused:
        await asyncio.sleep(0.6)  # custom-lint: disable=sleep-then-assert -- outlast the limit
        assert not asked.done()
        (elicitation_id,) = orchestration._harness_parked_elicitations
        resolved = await policy_client.post(
            f"/v1/sessions/{session_id}/events",
            json={
                "type": "approval",
                "data": {"elicitation_id": elicitation_id, "action": "cancel"},
            },
        )
        assert resolved.status_code == 202, resolved.text
    answer = (await asyncio.wait_for(asked, timeout=20)).raise_for_status().json()

    interrupt.assert_not_awaited()
    denied = [event for event in published if event["type"] == "response.policy_denied"]
    if case.endswith("person-leaves") and refused:
        assert any(e.get("reason") == "unanswered" for e in published)
    if refused:
        assert answer == refusal
        assert [(event["tool"], event["reason"]) for event in denied] == [(tool, _NOBODY)]
    else:
        # A person's own answer stays theirs: no reason of the server's, no banner.
        assert denied == []
        assert _NOBODY not in json.dumps(answer)
        if ask == "codex-call":
            assert answer == {"decision": "cancel"}
    cards = [event for event in published if event["type"] == "response.elicitation_request"]
    assert bool(cards) is (case != "unwatched")


@pytest.mark.parametrize(
    "terminal,query,headers,popup",
    [
        ("terminal_claude_main", "", {}, True),
        # Typed in, but no policy card pops up there.
        ("terminal_copilot_main", "?read_only=false", {}, False),
        # The REPL that the runner hosts for a session without a terminal shows every card.
        (terminal_resource_id(_REPL_TERMINAL_NAME, _REPL_TERMINAL_SESSION_KEY), "", {}, True),
        # Who only looks cannot answer in the terminal.
        ("terminal_claude_main", "?read_only=true", {}, None),
        # A shell of the session does not show the agent's question.
        ("terminal_bash_s1", "", {}, None),
        ("terminal_claude_main", "", {RUNNER_TUNNEL_TOKEN_HEADER: "token"}, None),
        ("terminal_claude_main", "", {"X-Forwarded-Email": "machine@example.com"}, None),
    ],
    ids=["claude", "copilot", "hosted-repl", "read-only", "shell", "agent", "machine"],
)
def test_who_can_type_in_the_sessions_terminal_counts_as_watching(
    monkeypatch: pytest.MonkeyPatch,
    terminal: str,
    query: str,
    headers: dict[str, str],
    popup: bool | None,
) -> None:
    from omnigent._fork import patches
    from omnigent.server.auth import UnifiedAuthProvider

    patches.install()
    from omnigent.server.routes import terminal_attach

    watching: dict[str, list[Any]] = {}
    monkeypatch.setattr(unattended, "_person_streams", watching)
    monkeypatch.setenv("OMNIGENT_MACHINE_SUB", "machine@example.com")

    class Runner:
        """The runner's end: tells who counts once it is connected, then stays open."""

        def __init__(self) -> None:
            self.told = False

        async def __aenter__(self) -> "Runner":
            return self

        async def __aexit__(self, *_exc: object) -> None:
            return None

        async def recv(self) -> str:
            if self.told:
                await asyncio.Event().wait()
            self.told = True
            return json.dumps(
                {key: [(who, shows) for who, _, shows in value] for key, value in watching.items()}
            )

    monkeypatch.setattr(terminal_attach, "get_runner_ws_factory", lambda: lambda _path: Runner())
    app = FastAPI()
    app.state.permission_store = None
    app.include_router(
        terminal_attach.create_terminal_attach_router(
            auth_provider=UnifiedAuthProvider(source="header")
        )
    )
    path = f"/sessions/conv_1/resources/terminals/{terminal}/attach{query}"
    who = {"X-Forwarded-Email": "owner@example.com", **headers}

    with TestClient(app).websocket_connect(path, headers=who) as attached:
        told = json.loads(attached.receive_text())

    assert told == ({} if popup is None else {"conv_1": [["owner@example.com", popup]]})
    # Detached again: nobody is left.
    assert watching == {}


@pytest.mark.parametrize(
    "attached,popup,sees_policy_card,sees_question",
    [
        ("child", None, True, True),
        ("parent", None, True, True),
        ("child", True, True, True),
        ("child", False, False, True),
        # A parent's terminal pops up only the parent's own cards.
        ("parent", True, False, True),
    ],
    ids=["stream", "parent-stream", "popup", "no-popup", "parent-popup"],
)
def test_a_terminal_without_a_popup_does_not_watch_a_policys_card(
    runtime_init: None,
    monkeypatch: pytest.MonkeyPatch,
    attached: str,
    popup: bool | None,
    sees_policy_card: bool,
    sees_question: bool,
) -> None:
    from omnigent.runtime import get_conversation_store

    store = get_conversation_store()
    parent = store.create_conversation(labels={SCHEDULED_TASK_RUN_LABEL_KEY: "run_1"})
    child = store.create_conversation(kind="sub_agent", parent_conversation_id=parent.id)
    session_id = {"parent": parent.id, "child": child.id}[attached]
    monkeypatch.setattr(unattended, "_person_streams", {session_id: [(None, None, popup)]})
    # The disposition asks about a policy's card: without a watcher that sees it, it refuses.
    assert _refused(child) is not sees_policy_card
    assert unattended._is_watched(child.id) is sees_question


@pytest.mark.parametrize(
    "host_watcher,headers,sees_card",
    [
        ((None, None, True), {}, True),
        # Nobody is at the terminal, or the person has the host session open in a browser.
        (None, {}, False),
        (PERSON, {}, False),
        (("reader@example.com", Mock(), True), {}, False),
        ((None, None, True), {ORCHESTRATION_SOURCE_HEADER: "conv_1"}, False),
    ],
    ids=["terminal", "nobody", "browser", "no-access", "agent"],
)
async def test_a_person_who_switched_the_hosted_repl_watches_the_session_it_shows(
    runtime_init: None,
    monkeypatch: pytest.MonkeyPatch,
    host_watcher: tuple[Any, Any, bool | None] | None,
    headers: dict[str, str],
    sees_card: bool,
) -> None:
    from omnigent._fork import patches
    from omnigent.runtime import get_conversation_store

    patches.install()
    from omnigent.server.routes.sessions import _stream_live_events

    monkeypatch.setattr(unattended, "_may_answer", lambda viewer, *_: viewer is None)
    store = get_conversation_store()
    shown = store.create_conversation(labels={SCHEDULED_TASK_RUN_LABEL_KEY: "run_1"})
    watching = {"conv_repl": [host_watcher]} if host_watcher else {}
    monkeypatch.setattr(unattended, "_person_streams", watching)
    monkeypatch.setenv(unattended.HOSTED_REPL_ENV, "conv_repl")
    assert _refused(shown)

    request = _Stream({**unattended.viewer_headers(), **headers})
    stream = _stream_live_events(request, shown.id)  # type: ignore[arg-type]
    await anext(stream)
    assert _refused(shown) is not sees_card
    assert unattended._is_watched(shown.id) is sees_card
    await stream.aclose()

    assert _refused(shown)
    assert unattended._hosted_views == {}


@pytest.mark.parametrize("scheduled", [False, True], ids=["assisted", "scheduled-run"])
async def test_only_a_scheduled_runs_card_expires_at_a_terminal_without_a_popup(
    runtime_init: None, monkeypatch: pytest.MonkeyPatch, scheduled: bool
) -> None:
    """A person who started the session is at its terminal: the card waits for them."""
    from omnigent.runtime import get_conversation_store

    labels = {unattended.LABEL: "copilot-native", unattended.MODE: unattended.REVIEW_MODES[1]}
    if scheduled:
        labels = {SCHEDULED_TASK_RUN_LABEL_KEY: "run_1"}
    session = get_conversation_store().create_conversation(labels=labels)
    monkeypatch.setattr(unattended, "_WATCH_INTERVAL_SECONDS", 0)
    monkeypatch.setattr(unattended, "UNWATCHED_CARD_SECONDS", 0.05)
    popupless = {session.id: [(None, None, False)]}
    monkeypatch.setattr(unattended, "_person_streams", popupless)
    assert contextvars.copy_context().run(_refused, session) is scheduled

    # A card shown in a browser that is then closed, the terminal still attached.
    monkeypatch.setattr(unattended, "_person_streams", {session.id: [PERSON]})
    context = contextvars.copy_context()
    assert not context.run(_refused, session)
    monkeypatch.setattr(unattended, "_person_streams", popupless)
    checks = iter(range(200))
    expired = await asyncio.create_task(
        unattended._until_unwatched(session.id, lambda: next(checks, None) is not None),
        context=context,
    )
    assert expired is scheduled


@pytest.mark.parametrize("phase", ["tool_call", "request", "llm_request"])
async def test_a_policys_own_question_is_never_answered_as_the_terminals(
    policy_app: FastAPI, monkeypatch: pytest.MonkeyPatch, phase: str
) -> None:
    from omnigent.server.schemas import ElicitationRequestParams

    policy_app.state.feature_flags = resolve_feature_flags(
        {"OMNIGENT_FEATURES": "unattended_sessions"}
    )
    looked_up = Mock(side_effect=AssertionError("the policy's card has its own rule"))
    monkeypatch.setattr("omnigent.runtime.get_conversation_store", looked_up)
    original = AsyncMock(return_value="the card's answer")
    params = ElicitationRequestParams(
        mode="form", message="Go on?", phase=phase, policy_name="claude_native_guard"
    )

    answer = await unattended._bound_own_card(original, None)(
        Mock(app=policy_app), session_id="conv_1", params=params
    )

    assert answer == "the card's answer"


@pytest.mark.parametrize("stays", [True, False])
async def test_the_card_of_an_mcp_call_ends_after_the_last_person_left(
    policy_client: httpx.AsyncClient,
    policy_app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
    stays: bool,
) -> None:
    """The runner waits for this card, so it is told, and a retry of the call is denied."""
    from omnigent.runtime import pending_elicitations

    policy_app.state.feature_flags = resolve_feature_flags(
        {"OMNIGENT_FEATURES": "unattended_sessions"}
    )
    monkeypatch.setattr(unattended, "UNWATCHED_CARD_SECONDS", 0.2)
    monkeypatch.setattr(unattended, "_WATCH_INTERVAL_SECONDS", 0.02)
    monkeypatch.setattr(orchestration, "_pending_policy_ask_writes", {})
    monkeypatch.setattr(
        helpers, "_pending_policy_ask_writes", orchestration._pending_policy_ask_writes
    )
    runner = AsyncMock()
    monkeypatch.setattr(orchestration, "_forward_approval_to_runner", runner)
    agent = await create_test_agent(
        policy_client, executor={"type": "omnigent", "config": {"harness": "claude-sdk"}}
    )
    created = await policy_client.post(
        "/v1/sessions", json={"agent_id": agent["id"], "permission_mode": "assisted"}
    )
    session_id = created.raise_for_status().json()["id"]
    policy = await policy_client.post(
        f"/v1/sessions/{session_id}/policies",
        json={
            "name": "guard",
            "type": "python",
            "handler": "omnigent.policies.builtins.orchestration.blast_radius",
            "factory_params": {"gate_pushes": True},
        },
    )
    policy.raise_for_status()
    watching = {session_id: [PERSON]}
    monkeypatch.setattr(unattended, "_person_streams", watching)
    call_params = {"name": "PowerShell", "arguments": {"command": "Remove-Item -Recurse x"}}

    async def call_tool(**answer: object) -> dict[str, Any]:
        response = await policy_client.post(
            f"/v1/sessions/{session_id}/mcp",
            json={
                "jsonrpc": "2.0",
                "method": "tools/call",
                "id": 1,
                "params": {**call_params, **answer},
            },
        )
        return response.raise_for_status().json()

    await call_tool()
    [elicitation_id] = orchestration._pending_policy_ask_writes
    if stays:
        await asyncio.sleep(0.6)  # custom-lint: disable=sleep-then-assert -- outlast the limit
        assert elicitation_id in orchestration._pending_policy_ask_writes
        runner.assert_not_awaited()
    watching.clear()
    async with asyncio.timeout(5):
        while not runner.await_count:
            await asyncio.sleep(0.02)
    assert runner.await_args.args[1] == {"elicitation_id": elicitation_id, "action": "cancel"}
    assert pending_elicitations.lookup(elicitation_id) is None
    retried = await call_tool(
        requestState=json.dumps({"elicitation_id": elicitation_id, "session_id": session_id}),
        inputResponses={elicitation_id: {"action": "accept"}},
    )
    assert retried["error"]["message"] == "Tool call denied by user"


async def test_the_runner_is_told_when_a_registry_mcp_call_brings_no_router(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server_router = Mock()
    resolve = AsyncMock()
    monkeypatch.setattr(common, "_server_runner_router", server_router)
    monkeypatch.setattr(unattended, "_until_unwatched", AsyncMock(return_value=True))
    monkeypatch.setattr(helpers, "_apply_pending_policy_ask_writes", AsyncMock())
    monkeypatch.setattr(orchestration, "_resolve_elicitation", resolve)
    store = Mock()
    shown = unattended._shown_to_watcher.set(True)
    try:
        unattended.end_unwatched_card(Mock(id="conv_a"), "elicit_a", store, Mock(), None)
    finally:
        unattended._shown_to_watcher.reset(shown)
    await asyncio.gather(*unattended._card_watchers)

    verdict = {"elicitation_id": "elicit_a", "action": "cancel"}
    resolve.assert_awaited_once_with("conv_a", verdict, server_router, store)


def _gated_ask(monkeypatch: pytest.MonkeyPatch, bound: float) -> tuple[Mock, Mock, PolicyResult]:
    """A Copilot session with a policy gate whose card is bound for *bound* seconds."""
    from omnigent.inner import acp_copilot_policy_hook

    monkeypatch.setattr(unattended, "_serving_flag", lambda: True)
    monkeypatch.setattr(acp_copilot_policy_hook, "GATE_REVIEW_SECONDS", 60 + bound)
    # It would open the database of whichever test last built a server.
    monkeypatch.setattr(orchestration, "_spawn_native_approval_popup_forward", Mock())
    store = Mock()
    store.get_labels.return_value = {LABEL: "copilot", MODE: "assisted"}
    store.get_conversation.return_value = None
    engine = Mock(ask_timeout=86400)
    engine.spec_for.return_value = None
    result = PolicyResult(
        action=PolicyAction.ASK,
        reason="Approve?",
        deciding_policies=["guard"],
        set_labels={"approved": "1"},
        state_updates=[Mock()],
    )
    return store, engine, result


async def test_a_sibling_ask_that_waited_for_the_gate_lock_is_not_carded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The gate's limit began when the call arrived, not when the lock came free."""
    assert routes_hooks._native_ask_gate_lock is helpers._native_ask_gate_lock
    store, engine, result = _gated_ask(monkeypatch, bound=0.1)
    card = AsyncMock(return_value=Mock(action="accept"))
    monkeypatch.setattr(orchestration, "_publish_and_wait_for_harness_elicitation", card)
    first = helpers._native_ask_gate_lock("conv_siblings", "guard")
    await first.acquire()

    async def sibling() -> bool:
        async with helpers._native_ask_gate_lock("conv_siblings", "guard"):
            return await orchestration._hold_native_ask_gate_impl(
                _Stream({}),
                session_id="conv_siblings",
                phase=Phase.TOOL_CALL,
                data={"name": "PowerShell"},
                engine=engine,
                result=result,
                conversation_store=store,
            )

    task = asyncio.create_task(sibling())
    await asyncio.sleep(0.3)
    first.release()
    assert await asyncio.wait_for(task, timeout=5) is False
    card.assert_not_called()
    engine.apply_label_writes.assert_not_called()


async def test_an_accept_after_the_bound_applies_nothing_and_the_card_clears(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from omnigent.server.routes import sessions as sessions_facade

    store, engine, result = _gated_ask(monkeypatch, bound=0.2)
    monkeypatch.setattr(sessions_facade, "_HARNESS_ELICITATION_REPARK_GRACE_S", 0.01)
    cleared = Mock(wraps=orchestration._publish_elicitation_resolved)
    monkeypatch.setattr(orchestration, "_publish_elicitation_resolved", cleared)
    task = asyncio.create_task(
        orchestration._hold_native_ask_gate_impl(
            _Stream({}),
            session_id=LATE,
            phase=Phase.TOOL_CALL,
            data={"name": "PowerShell"},
            engine=engine,
            result=result,
            conversation_store=store,
            elicitation_id="elicit_late",
        )
    )
    assert await asyncio.wait_for(task, timeout=5) is False
    await orchestration._resolve_elicitation(
        LATE, {"elicitation_id": "elicit_late", "action": "accept"}, None
    )
    await asyncio.sleep(0.1)
    engine.apply_label_writes.assert_not_called()
    engine.apply_state_updates.assert_not_called()
    assert not orchestration._harness_parked_elicitations
    assert call(LATE, "elicit_late", reason="unanswered") in cleared.call_args_list


async def _hosted_repl_env() -> dict[str, str]:
    """The environment the runner gives the REPL it starts for a session's terminal view."""
    from omnigent._fork import patches

    patches.install()
    from omnigent.runner.native.orchestration import _auto_create_repl_terminal
    from omnigent.runner.resource_registry import SessionResourceRegistry

    class Launched(Exception):
        """The terminal was launched; the test needs nothing after that."""

    terminals = Mock(launch=AsyncMock(side_effect=Launched))
    with pytest.raises(Launched):
        await _auto_create_repl_terminal(
            "conv_repl", SessionResourceRegistry(terminals), Mock(), server_client=AsyncMock()
        )
    return terminals.launch.await_args.kwargs["spec"].env


@pytest.mark.parametrize("hosted", [False, True], ids=["by-hand", "by-the-runner"])
def test_only_a_repl_that_a_person_started_says_so_on_its_requests(
    monkeypatch: pytest.MonkeyPatch, hosted: bool
) -> None:
    """The runner's own REPL runs in every session without a terminal, watched or not."""
    import omnigent.chat as chat_module

    monkeypatch.delenv(unattended.HOSTED_REPL_ENV, raising=False)
    if hosted:
        for name, value in asyncio.run(_hosted_repl_env()).items():
            monkeypatch.setenv(name, value)
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200, headers={"content-type": "text/event-stream"}, text="event: x\ndata: [DONE]\n\n"
        )

    real_open = chat_module.open_sdk_client

    async def run_repl(client: object, *args: object, **kwargs: object) -> None:
        async for _ in client.sessions.stream("conv_repl"):  # type: ignore[attr-defined]
            pass

    monkeypatch.setattr(
        chat_module,
        "open_sdk_client",
        lambda *a, **kw: real_open(*a, transport=httpx.MockTransport(handler), **kw),
    )
    monkeypatch.setattr(chat_module, "_server_auth", lambda *_a, **_kw: None)
    monkeypatch.setattr("omnigent.repl.run_repl", run_repl)
    monkeypatch.setattr("omnigent.repl._tmux_pane.register_pane", lambda **_kw: None)
    chat_module._run_repl("http://127.0.0.1:9", "agent", None)
    assert [r.headers.get(unattended.VIEWER_HEADER) for r in seen] == [
        "hosted:conv_repl" if hosted else unattended.REPL_VIEWER
    ]
    assert unattended._opened_by_person(seen[0], None) is not hosted  # type: ignore[arg-type]


# What an ACP agent needs to be told the reason; the other harnesses ignore it.
_ACP = {"unattended_rejection": True}


@pytest.mark.parametrize(
    "labels,enabled,watched,reason,expected",
    [
        ({LABEL: "copilot", MODE: "assisted"}, True, False, None, ("Approval required", None)),
        ({LABEL: "copilot", MODE: "assisted"}, True, True, None, None),
        ({LABEL: "copilot", MODE: "assisted"}, False, False, None, None),
        ({LABEL: "copilot", MODE: "manual"}, True, False, None, None),
        ({}, True, False, None, None),
        ({SCHEDULED_TASK_RUN_LABEL_KEY: "run_1"}, True, False, None, ("Approval required", _ACP)),
        ({SCHEDULED_TASK_RUN_LABEL_KEY: "run_1"}, True, True, None, None),
        ({SCHEDULED_TASK_RUN_LABEL_KEY: "run_1"}, False, False, None, None),
        (
            {LABEL: "acp:example", MODE: "assisted"},
            True,
            False,
            "guard: Could not check this shell command: x. Approve to run it?",
            (
                "guard: Could not check this shell command: x. Approve to run it?"
                " Write the command in a simpler form, so that it can be checked.",
                _ACP,
            ),
        ),
    ],
)
def test_the_unattended_disposition_rejects_an_unwatched_ask(
    monkeypatch: pytest.MonkeyPatch,
    labels: dict[str, str],
    enabled: bool,
    watched: bool,
    reason: str | None,
    expected: tuple[str, dict[str, bool] | None] | None,
) -> None:
    from types import SimpleNamespace

    from omnigent.runtime.tool_events import AskDisposition, PolicyAsk

    stream = Mock()
    monkeypatch.setattr(helpers, "session_stream", stream)
    # A session with nothing above it.
    store = Mock(get_conversation=Mock(return_value=None))
    monkeypatch.setattr("omnigent.runtime.get_conversation_store", lambda: store)
    monkeypatch.setattr(unattended, "_person_streams", {"conv_1": [PERSON]} if watched else {})
    flags = resolve_feature_flags({"OMNIGENT_FEATURES": "unattended_sessions"} if enabled else {})
    session = SimpleNamespace(id="conv_1", labels=labels, root_conversation_id="conv_1")
    ask = PolicyAsk(session, flags, "PowerShell", "tool_call", reason)  # type: ignore[arg-type]

    context = contextvars.copy_context()
    # An earlier question in the same task got a card.
    context.run(unattended._shown_to_watcher.set, True)
    result = context.run(unattended._UnattendedDisposition().disposition, ask)

    assert result == (AskDisposition(*expected) if expected else None)
    assert stream.publish.called is bool(expected)
    assert context[unattended._shown_to_watcher] is watched


def test_the_banner_of_an_ask_without_a_tool_names_no_phase(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    from omnigent.runtime.tool_events import PolicyAsk

    stream = Mock()
    monkeypatch.setattr(helpers, "session_stream", stream)
    store = Mock(get_conversation=Mock(return_value=None))
    monkeypatch.setattr("omnigent.runtime.get_conversation_store", lambda: store)
    monkeypatch.setattr(unattended, "_person_streams", {})
    flags = resolve_feature_flags({"OMNIGENT_FEATURES": "unattended_sessions"})
    labels = {LABEL: "copilot", MODE: "assisted"}
    session = SimpleNamespace(id="conv_1", labels=labels, root_conversation_id="conv_1")
    ask = PolicyAsk(session, flags, "llm_request", "llm_request", "Over budget.")  # type: ignore[arg-type]

    contextvars.copy_context().run(unattended._UnattendedDisposition().disposition, ask)

    assert stream.publish.call_args.args[1]["reason"] == (
        "This did not run, because nobody is watching this session. Over budget."
    )


@pytest.mark.parametrize("opened", ["parent", "root"])
@pytest.mark.parametrize("level,gets_card", [(LEVEL_EDIT, True), (LEVEL_READ, False)])
async def test_who_has_a_session_above_open_gets_a_sub_agents_card(
    auth_app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
    opened: str,
    level: int,
    gets_card: bool,
) -> None:
    """The card is mirrored into the streams of the sessions above, so it can be answered there."""
    from omnigent._fork import patches
    from omnigent.runtime import get_conversation_store

    patches.install()
    from omnigent.server.routes.sessions import _stream_live_events

    monkeypatch.setattr(unattended, "_person_streams", {})
    store = get_conversation_store()
    root = store.create_conversation(labels={SCHEDULED_TASK_RUN_LABEL_KEY: "run_1"})
    parent = store.create_conversation(kind="sub_agent", parent_conversation_id=root.id)
    child = store.create_conversation(kind="sub_agent", parent_conversation_id=parent.id)
    permissions = auth_app.state.permission_store
    permissions.ensure_user("viewer@example.com")
    permissions.grant("viewer@example.com", root.id, level)

    assert _refused(child)
    stream = _stream_live_events(
        _Stream({"user-agent": "Mozilla/5.0 (Windows NT 10.0) Chrome/130"}, auth_app),  # type: ignore[arg-type]
        {"parent": parent.id, "root": root.id}[opened],
        viewer_user_id="viewer@example.com",
        presence_root_id=root.id,
    )
    await anext(stream)
    assert _refused(child) is not gets_card
    await stream.aclose()
    assert _refused(child)


@pytest.mark.parametrize(
    "labels,refused",
    [
        ({LABEL: "claude-sdk", MODE: "assisted"}, True),
        ({LABEL: "copilot", MODE: "assisted"}, True),
        ({LABEL: "claude-sdk", MODE: "manual"}, False),
        ({}, False),
    ],
)
def test_a_sub_agent_runs_in_the_mode_of_the_session_a_person_started(
    runtime_init: None, monkeypatch: pytest.MonkeyPatch, labels: dict[str, str], refused: bool
) -> None:
    from omnigent.runtime import get_conversation_store

    monkeypatch.setattr(unattended, "_person_streams", {})
    store = get_conversation_store()
    root = session = store.create_conversation(labels=labels)
    for _ in range(2):
        session = store.create_conversation(kind="sub_agent", parent_conversation_id=session.id)
        assert LABEL not in session.labels
        assert _refused(session) is refused
    # A schedule that starts its run in this session covers the sub-agents it already has.
    store.update_scheduled_run_label(root.id, "run_1", action="begin")
    assert _refused(session)


@pytest.mark.parametrize("watched", [True, False])
async def test_a_message_posted_to_a_scheduled_run_does_not_wait_for_nobody(
    policy_client: httpx.AsyncClient,
    policy_app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
    watched: bool,
) -> None:
    from omnigent._fork import patches
    from omnigent.runtime import get_conversation_store

    patches.install()
    policy_app.state.feature_flags = resolve_feature_flags(
        {"OMNIGENT_FEATURES": "unattended_sessions"}
    )
    monkeypatch.setattr(unattended, "UNWATCHED_CARD_SECONDS", 0.2)
    monkeypatch.setattr(unattended, "_WATCH_INTERVAL_SECONDS", 0.02)
    agent = await create_test_agent(
        policy_client, executor={"type": "omnigent", "config": {"harness": "claude-sdk"}}
    )
    created = await policy_client.post("/v1/sessions", json={"agent_id": agent["id"]})
    session_id = created.raise_for_status().json()["id"]
    get_conversation_store().update_scheduled_run_label(session_id, "run_1", action="begin")
    policy = await policy_client.post(
        f"/v1/sessions/{session_id}/policies",
        json={
            "name": "guard",
            "type": "python",
            "handler": "omnigent.policies.builtins.cel.cel_policy",
            "factory_params": {
                "expression": 'event.type == "request" '
                '? {"result": "ASK", "reason": "Needs a person"} : {"result": "ALLOW"}'
            },
        },
    )
    policy.raise_for_status()
    watching = {session_id: [PERSON]} if watched else {}
    monkeypatch.setattr(unattended, "_person_streams", watching)
    message = {"role": "user", "content": [{"type": "input_text", "text": "Go on"}]}
    posted = asyncio.create_task(
        policy_client.post(
            f"/v1/sessions/{session_id}/events", json={"type": "message", "data": message}
        )
    )
    if watched:
        async with asyncio.timeout(20):
            while not orchestration._harness_parked_elicitations:
                await asyncio.sleep(0.02)
        watching.clear()
    response = await asyncio.wait_for(posted, timeout=20)
    assert response.raise_for_status().json()["denied"] is True
    assert "Needs a person" in response.text
    assert not orchestration._harness_parked_elicitations


def test_a_disposition_can_only_reject() -> None:
    from omnigent.runtime.tool_events import AskDisposition

    assert {field.name for field in dataclasses.fields(AskDisposition)} == {
        "feedback",
        "response_data",
    }
    body = AskDisposition("no", {"result": "POLICY_ACTION_ALLOW"}).native_hook_body()
    assert body["result"] == "POLICY_ACTION_DENY"


def test_the_review_environment_covers_only_harnesses_without_upstream_launch_args() -> None:
    from omnigent.native.permission_modes import PERMISSION_LAUNCH_ARGS

    assert COPILOT.keys().isdisjoint(PERMISSION_LAUNCH_ARGS)
    for harness in [*PERMISSION_LAUNCH_ARGS, "claude-sdk", "codex", "acp:example"]:
        labels = {LABEL: harness, MODE: "assisted", EXECUTION: "plan"}
        assert review_env(labels, harness) == {}
        assert review_env(labels, "acp") == {}


def test_a_copilot_entry_with_other_arguments_gets_copilots_review_modes() -> None:
    labels = unattended.review_labels(
        "acp", "acp:copilot-cli--review", "allow-all", None, {}, "plan"
    )

    assert labels == {
        unattended.LABEL: "acp:copilot-cli",
        unattended.MODE: "allow-all",
        unattended.EXECUTION: "plan",
    }
