"""A session's automatic reviewer declines an ASK without blocking the next call."""

from pathlib import Path

import httpx
import pytest
import yaml

from tests._helpers.live_server import isolated_local_server
from tests._helpers.session import bundle_files, post_session_bundle
from tests.server.helpers import policy_tool_call_request


@pytest.mark.parametrize("harness", ["copilot", "claude-sdk", "codex", "acp:example"])
def test_assisted_policy_feedback(tmp_path: Path, harness: str) -> None:
    spec = {
        "spec_version": 1,
        "name": "review",
        "prompt": "Reply briefly.",
        "executor": {"type": "omnigent", "config": {"harness": harness}},
    }
    with (
        isolated_local_server(tmp_path, env={"OMNIGENT_FEATURES": "unattended_sessions"}) as url,
        httpx.Client(base_url=url, trust_env=False, timeout=30) as client,
    ):
        bundle = bundle_files({"config.yaml": yaml.safe_dump(spec).encode()})
        uploaded = (
            post_session_bundle(client.post, "/v1/sessions", bundle).raise_for_status().json()
        )
        agent = client.get(f"/v1/sessions/{uploaded['session_id']}").raise_for_status().json()
        created = (
            client.post(
                "/v1/sessions", json={"agent_id": agent["agent_id"], "permission_mode": "assisted"}
            )
            .raise_for_status()
            .json()
        )
        path = f"/v1/sessions/{created['id']}/policies"
        client.post(
            path,
            json={
                "name": "guard",
                "type": "python",
                "handler": "omnigent.policies.builtins.orchestration.blast_radius",
                "factory_params": {"gate_pushes": True},
            },
        ).raise_for_status()
        for command, action in [("& $tool", "DENY"), ("git status", "ALLOW")]:
            payload = policy_tool_call_request("PowerShell", {"command": command})
            verdict = client.post(f"{path}/evaluate", json=payload).raise_for_status().json()
            assert verdict["result"] == f"POLICY_ACTION_{action}"
            if action == "DENY":
                assert "rewrite the command in a checkable form" in verdict["reason"]
