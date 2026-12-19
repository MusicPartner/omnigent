"""Unattended sessions decline approval requests without parking the harness."""

from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from fastapi import FastAPI

from omnigent._fork.unattended import COPILOT, LABEL, copilot_env
from omnigent.server.feature_flags import resolve_feature_flags
from omnigent.server.routes._sessions import helpers
from omnigent.server.routes.sessions import routes_hooks
from tests.server.helpers import create_test_agent, policy_tool_call_request


@pytest.mark.parametrize(
    "harness,mode",
    [
        ("claude-native", "auto"),
        ("codex-native", "approve-for-me"),
        ("copilot", "assisted"),
        ("acp:copilot-cli", "assisted"),
        ("copilot", "manual"),
        ("acp:copilot-cli", "manual"),
    ],
)
async def test_unattended_review(
    policy_client: httpx.AsyncClient,
    policy_app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
    harness: str,
    mode: str,
) -> None:
    client, app = policy_client, policy_app
    agent = await create_test_agent(
        client, executor={"type": "omnigent", "config": {"harness": harness}}
    )
    body = {"agent_id": agent["id"], "permission_mode": mode}
    off = await client.post("/v1/sessions", json=body)
    if harness in COPILOT:
        assert off.status_code == 400
    else:
        assert LABEL not in off.raise_for_status().json()["labels"]
    app.state.feature_flags = resolve_feature_flags({"OMNIGENT_FEATURES": "unattended_sessions"})
    excluded = await client.post(
        "/v1/sessions", json={**body, "parent_session_id": agent["_session_id"]}
    )
    if harness in COPILOT:
        assert excluded.status_code == 400
    else:
        assert LABEL not in excluded.raise_for_status().json()["labels"]
    forged = await client.post("/v1/sessions", json={**body, "labels": {LABEL: harness}})
    assert forged.status_code == 400
    created = await client.post("/v1/sessions", json=body)
    assert created.is_success, created.text
    session = created.json()
    assert session["labels"][LABEL] == harness
    if harness in COPILOT:
        target = COPILOT[harness]
        assert copilot_env(session["labels"], target, {}) == {
            f"HARNESS_{target.upper()}_PERMISSION_MODE": mode
        }
        assert copilot_env(session["labels"], "other", {}) == {}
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
    if mode == "manual":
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
            assert ("rewrite the command in a checkable form" in verdict["reason"]) == (
                kind == "unanalysable"
            )
        else:
            assert "irreversible" in verdict["reason"]
    app.state.feature_flags = resolve_feature_flags({})
    await client.post(
        f"{path}/evaluate", json=policy_tool_call_request("PowerShell", {"command": "& $tool"})
    )
    gate.assert_awaited_once()


async def test_refuse_unrestricted_modes(
    policy_client: httpx.AsyncClient, policy_app: FastAPI
) -> None:
    policy_app.state.feature_flags = resolve_feature_flags(
        {"OMNIGENT_FEATURES": "unattended_sessions"}
    )
    agent = await create_test_agent(
        policy_client, executor={"type": "omnigent", "config": {"harness": "copilot"}}
    )
    for extra in [
        *(
            {"permission_mode": mode}
            for mode in ("allow-all", "bypassPermissions", "dontAsk", "full-access")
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
