"""Unattended sessions decline approval requests without parking the harness."""

import dataclasses
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from fastapi import FastAPI

from omnigent._fork import unattended
from omnigent._fork.copilot_modes import EXECUTION_ENV
from omnigent._fork.unattended import COPILOT, EXECUTION, LABEL, MODE, copilot_env
from omnigent.native.bridge_labels import CLAUDE_NATIVE_BRIDGE_ID_LABEL_KEY
from omnigent.server.feature_flags import resolve_feature_flags
from omnigent.server.routes._sessions import helpers
from omnigent.server.routes.sessions import routes_hooks
from tests.server.helpers import create_test_agent, policy_tool_call_request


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
    if harness in COPILOT:
        target = COPILOT[harness]
        assert copilot_env(session["labels"], target, {}) == {
            f"HARNESS_{target.upper()}_PERMISSION_MODE": mode,
            EXECUTION_ENV: "agent",
        }
        assert copilot_env(session["labels"], "other", {}) == {}
    else:
        assert copilot_env(session["labels"], "acp", {}) == {}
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
    stream.has_subscribers.return_value = False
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
            assert verdict["reason"] in event["reason"]
            assert verdict.get("data") == (
                {"unattended_rejection": True} if harness == "acp:example" else None
            )
            assert ("rewrite the command in a checkable form" in verdict["reason"]) == (
                kind == "unanalysable"
            )
        else:
            assert "irreversible" in verdict["reason"]
    stream.reset_mock()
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
    assert "rewrite the command" in error["message"]
    assert stream.publish.call_args.args[1]["type"] == "response.policy_denied"
    assert error["message"] in stream.publish.call_args.args[1]["reason"]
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


@pytest.mark.parametrize("harness", ["copilot", "claude-sdk", "codex", "acp:example"])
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
            + (() if harness == "copilot" else ("allow-all",))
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


@pytest.mark.parametrize("harness", ["copilot", "acp:copilot-cli"])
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
    target = COPILOT[harness]
    assert copilot_env(created["labels"], target, {}) == {
        f"HARNESS_{target.upper()}_PERMISSION_MODE": "allow-all",
        EXECUTION_ENV: "plan",
    }
    # An execution mode alone keeps the default review, which is then applied and read back.
    only = await client.post(
        "/v1/sessions", json={"agent_id": agent["id"], "execution_mode": "autopilot"}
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


@pytest.mark.parametrize("enabled", [True, False])
def test_runner_start_drops_the_modes_once_the_flag_is_off(
    monkeypatch: pytest.MonkeyPatch, enabled: bool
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
    labels = {LABEL: "copilot", MODE: "allow-all", EXECUTION: "plan", "keep": "me"}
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
    assert sent == (labels if enabled else {LABEL: "copilot", "keep": "me"})
    assert session.labels == labels


def test_a_failing_flag_provider_reads_as_off(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken() -> None:
        raise RuntimeError("provider down")

    monkeypatch.setattr("omnigent.server.feature_flags._serving_feature_flags", broken)
    assert unattended._modes_off() is True


def test_outside_a_server_the_modes_are_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("omnigent.server.feature_flags._serving_feature_flags", None)
    labels = {MODE: "allow-all"}
    wrapped = unattended.wrap_session_init_payload(lambda session: session)
    assert wrapped(dataclasses.make_dataclass("S", ["labels"])(labels)).labels == labels


@pytest.mark.parametrize("harness", ["copilot", "acp:copilot-cli", "claude-sdk"])
@pytest.mark.parametrize("watched", [True, False])
async def test_only_copilot_asks_a_person_who_is_watching(
    policy_client: httpx.AsyncClient,
    policy_app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
    harness: str,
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
        "/v1/sessions", json={"agent_id": agent["id"], "permission_mode": "assisted"}
    )
    path = f"/v1/sessions/{created.raise_for_status().json()['id']}/policies"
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
    stream.has_subscribers.return_value = watched
    monkeypatch.setattr(routes_hooks, "_hold_native_ask_gate", gate)
    monkeypatch.setattr(helpers, "session_stream", stream)
    await client.post(
        f"{path}/evaluate", json=policy_tool_call_request("PowerShell", {"command": "& $tool"})
    )
    assert bool(gate.await_count) is (watched and harness in COPILOT)
