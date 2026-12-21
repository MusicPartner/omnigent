"""Unattended sessions decline approval requests without parking the harness."""

from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from fastapi import FastAPI

from omnigent._fork.unattended import COPILOT, EXECUTION, EXTRA_MODES, LABEL, MODE, copilot_env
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
            f"HARNESS_{target.upper()}_PERMISSION_MODE": mode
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
            for mode in ("allow-all", "bypassPermissions", "dontAsk", "full-access")
            if mode not in EXTRA_MODES.get(harness, ())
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


async def test_copilot_cli_allow_all_needs_flag_and_owner(
    policy_client: httpx.AsyncClient, policy_app: FastAPI
) -> None:
    agent = await create_test_agent(
        policy_client, executor={"type": "omnigent", "config": {"harness": "acp:copilot-cli"}}
    )
    body = {"agent_id": agent["id"], "permission_mode": "allow-all"}
    assert (await policy_client.post("/v1/sessions", json=body)).status_code == 400
    policy_app.state.feature_flags = resolve_feature_flags(
        {"OMNIGENT_FEATURES": "unattended_sessions"}
    )
    child = {**body, "parent_session_id": agent["_session_id"]}
    assert (await policy_client.post("/v1/sessions", json=child)).status_code == 400
    created = await policy_client.post("/v1/sessions", json=body)
    labels = created.raise_for_status().json()["labels"]
    assert copilot_env(labels, "acp", {}) == {"HARNESS_ACP_PERMISSION_MODE": "allow-all"}


@pytest.mark.parametrize("harness", ["copilot", "acp:copilot-cli"])
async def test_execution_mode_is_gated_validated_and_switchable(
    policy_client: httpx.AsyncClient, policy_app: FastAPI, harness: str
) -> None:
    agent = await create_test_agent(
        policy_client, executor={"type": "omnigent", "config": {"harness": harness}}
    )
    body = {"agent_id": agent["id"], "execution_mode": "plan"}
    assert (await policy_client.post("/v1/sessions", json=body)).status_code == 400
    policy_app.state.feature_flags = resolve_feature_flags(
        {"OMNIGENT_FEATURES": "unattended_sessions"}
    )
    assert (
        await policy_client.post("/v1/sessions", json={**body, "execution_mode": "yolo"})
    ).status_code == 400
    created = (await policy_client.post("/v1/sessions", json=body)).raise_for_status().json()
    assert created["labels"][EXECUTION] == "plan"
    patched = await policy_client.patch(
        f"/v1/sessions/{created['id']}", json={"execution_mode": "autopilot"}
    )
    assert patched.raise_for_status().json()["labels"][EXECUTION] == "autopilot"
    forged = await policy_client.patch(
        f"/v1/sessions/{created['id']}", json={"labels": {EXECUTION: "agent"}}
    )
    assert forged.status_code == 400


async def test_execution_mode_refused_for_other_harnesses(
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
