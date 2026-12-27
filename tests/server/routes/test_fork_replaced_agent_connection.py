"""A new bundle for a session's agent cannot take the session off its project's connection."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from omnigent.managed_connections import ManagedConnections
from tests.server.helpers import build_agent_bundle
from tests.server.routes.test_managed_connections_api import (  # noqa: F401
    BODY,
    _as,
    app_and_service,
)


def _bundle(harness: str, **executor: Any) -> dict[str, Any]:
    block = {"type": "omnigent", "config": {"harness": harness}, **executor}
    content = build_agent_bundle("agent", executor=block, include_llm=False)
    return {"bundle": ("agent.tar.gz", content, "application/gzip")}


async def _session(client: httpx.AsyncClient, project: str | None, harness: str) -> str:
    created = await client.post(
        "/v1/sessions",
        data={"metadata": json.dumps({"project_id": project} if project else {})},
        files=_bundle(harness),
    )
    assert created.status_code == 201, created.text
    return created.json()["session_id"]


@pytest.mark.parametrize(
    ("bound", "enforce", "before", "after", "refusal"),
    [
        ("claude", True, "claude-sdk", "pi", "uses the project's Claude connection"),
        ("claude", False, "claude-sdk", "codex", "uses the project's Claude connection"),
        ("copilot", False, "acp:copilot-cli", "acp:other", "uses the project's Copilot"),
        ("claude", True, "pi", "claude-sdk", "requires its Claude connection"),
        ("claude", True, "pi", "acp:other", "requires its Claude connection"),
        ("claude", True, "claude-sdk", "claude-native", None),
        ("claude", True, "pi", "codex", None),
        ("claude", False, "pi", "claude-sdk", None),
        (None, False, "claude-sdk", "codex", None),
    ],
)
async def test_a_new_bundle_keeps_the_session_on_its_connection(
    app_and_service: tuple[FastAPI, ManagedConnections],  # noqa: F811
    bound: str | None,
    enforce: bool,
    before: str,
    after: str,
    refusal: str | None,
) -> None:
    app, _ = app_and_service
    async with _as(app, "alice") as alice:
        project = (await alice.post("/v1/projects", json={"name": "p"})).json()["id"]
        if bound:
            made = (await alice.post("/v1/managed-connections", json=BODY)).json()["id"]
            binding = {"source": "managed", "connection_id": made, "enforce": enforce}
            config = {"connections": {bound: binding}}
            stored = await alice.patch(f"/v1/projects/{project}", json={"config": config})
            assert stored.status_code == 200, stored.text
        session = await _session(alice, project, before)
        url = f"/v1/sessions/{session}/agent"
        version = (await alice.get(url)).json()["version"]

        replaced = await alice.put(url, files=_bundle(after))

        now = (await alice.get(url)).json()["version"]
    if refusal is None:
        assert replaced.status_code == 200, replaced.text
        assert now == version + 1
    else:
        assert replaced.status_code == 400, replaced.text
        assert refusal in replaced.text
        assert now == version
