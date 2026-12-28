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
    harness, own_login, _ = harness.partition("+own-login")
    if own_login:
        executor["auth"] = {"type": "api_key", "api_key": "sk-agent"}
    block = {"type": "omnigent", "config": {"harness": harness}, **executor}
    content = build_agent_bundle("agent", executor=block, include_llm=False)
    return {"bundle": ("agent.tar.gz", content, "application/gzip")}


async def _session(client: httpx.AsyncClient, project: str | None, bundle: dict[str, Any]) -> str:
    created = await client.post(
        "/v1/sessions",
        data={"metadata": json.dumps({"project_id": project} if project else {})},
        files=bundle,
    )
    assert created.status_code == 201, created.text
    return created.json()["session_id"]


@pytest.mark.parametrize(
    ("bound", "enforce", "before", "after", "refusal"),
    [
        ("claude", True, "claude-sdk", "pi", "Start a new session with that agent"),
        ("claude", False, "claude-sdk", "codex", "uses the project's Claude connection"),
        (
            "copilot",
            False,
            "acp:copilot-cli",
            "acp:other",
            "Start a new session with another agent",
        ),
        ("claude", True, "pi", "claude-sdk", "in the project with the new agent"),
        ("claude", True, "pi", "acp:other", "Start a session with another agent"),
        ("claude", True, "claude-sdk", "claude-sdk+own-login", "has its own sign-in"),
        ("claude", True, "pi", "claude-native+own-login", "has its own sign-in"),
        ("claude", True, "copilot", "copilot-native+own-login", None),
        ("claude", False, "claude-sdk", "claude-sdk+own-login", None),
        ("claude", False, "claude-sdk+own-login", "claude-native+own-login", None),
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
        session = await _session(alice, project, _bundle(before))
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
        assert "The agent was not replaced." in replaced.text
        assert "session was not started" not in replaced.text
        assert now == version


async def test_a_session_of_an_agent_with_its_own_login_is_not_created(
    app_and_service: tuple[FastAPI, ManagedConnections],  # noqa: F811
) -> None:
    app, _ = app_and_service
    async with _as(app, "alice") as alice:
        project = (await alice.post("/v1/projects", json={"name": "p"})).json()["id"]
        made = (await alice.post("/v1/managed-connections", json=BODY)).json()["id"]
        for enforce, status in ((False, 201), (True, 400)):
            binding = {"source": "managed", "connection_id": made, "enforce": enforce}
            config = {"connections": {"claude": binding}}
            await alice.patch(f"/v1/projects/{project}", json={"config": config})
            created = await alice.post(
                "/v1/sessions",
                data={"metadata": json.dumps({"project_id": project})},
                files=_bundle("claude-sdk+own-login"),
            )
            assert created.status_code == status, created.text
    assert "own sign-in (executor.auth). Remove that from the agent" in created.text


async def test_an_identical_bundle_is_taken_after_the_project_started_to_enforce(
    app_and_service: tuple[FastAPI, ManagedConnections],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app, _ = app_and_service
    async with _as(app, "alice") as alice:
        project = (await alice.post("/v1/projects", json={"name": "p"})).json()["id"]
        bundle = _bundle("claude-sdk")
        session = await _session(alice, project, bundle)
        made = (await alice.post("/v1/managed-connections", json=BODY)).json()["id"]
        binding = {"source": "managed", "connection_id": made, "enforce": True}
        config = {"connections": {"claude": binding}}
        stored = await alice.patch(f"/v1/projects/{project}", json={"config": config})
        assert stored.status_code == 200, stored.text

        url = f"/v1/sessions/{session}/agent"
        same = await alice.put(url, files=bundle)
        # The CLI packs the same files again; the archive has another time in it.
        with monkeypatch.context() as later:
            later.setattr("time.time", lambda: 1_000_000_000.0)
            packed_again = _bundle("claude-sdk")
        again = await alice.put(url, files=packed_again)
        other = await alice.put(url, files=_bundle("claude-sdk", model="team-model"))

    assert packed_again != bundle
    assert (same.status_code, again.status_code) == (200, 200), again.text
    assert other.status_code == 400, other.text
