"""Binding a project's Copilot connection through ``/v1/projects/{id}/connections/copilot``."""

from __future__ import annotations

from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from omnigent._fork import project_connection_copilot
from omnigent.managed_connections import ManagedConnections
from omnigent.project_connections import ProjectConnectionError
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from tests._helpers.managed_route import routed_labels
from tests._helpers.session import bundle_files, post_session_bundle
from tests.runner.test_fork_copilot_native_launch import start  # noqa: F401 - fixture
from tests.runner.test_fork_native_connection_launch import CASES, _serve
from tests.server.routes.test_managed_connections_api import (  # noqa: F401 - fixture
    BODY,
    KEY,
    _as,
    app_and_service,
)
from tests.server.routes.test_project_connections_gates import (  # noqa: F401 - fixture
    AGENT_ID,
    CID,
    _stored_project,
    make_client,
)


async def test_a_project_binds_a_copilot_connection_and_only_a_managed_one(
    app_and_service: tuple[FastAPI, ManagedConnections],  # noqa: F811  (imported fixture)
) -> None:
    app, _ = app_and_service
    async with _as(app, "alice") as alice:
        created = await alice.post(
            "/v1/managed-connections", json={**BODY, "harnesses": ["copilot"]}
        )
        assert created.status_code == 200, created.text
        assert created.json()["harnesses"] == ["copilot"]
        connection = created.json()["id"]
        project = (await alice.post("/v1/projects", json={"name": "p"})).json()["id"]

        bound = await alice.put(
            f"/v1/projects/{project}/connections/copilot",
            json={"source": "managed", "connection_id": connection},
        )
        assert bound.status_code == 200, bound.text
        assert bound.json()["config"]["connections"]["copilot"]["connection_id"] == connection
        assert KEY not in bound.text

        native = await alice.put(
            f"/v1/projects/{project}/connections/copilot", json={"source": "harness-native"}
        )
        assert native.status_code == 400
        assert "must be a managed connection" in native.text

        # A Copilot-only connection cannot serve the Claude family.
        claude = await alice.put(
            f"/v1/projects/{project}/connections/claude",
            json={"source": "managed", "connection_id": connection},
        )
        assert claude.status_code == 400


@pytest.mark.parametrize("enforce", [True, False])
async def test_arguments_patched_into_a_session_are_checked_when_it_starts(
    enforce: bool,
    make_client: Callable[[str, bool], httpx.AsyncClient],  # noqa: F811
    start: Callable[..., Any],  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fetch = _serve(CASES["enforced"], monkeypatch, [])
    monkeypatch.setattr(project_connection_copilot, "fetch_managed_connection", fetch)
    binding = {"source": "managed", "connection_id": CID, "enforce": enforce}

    async with make_client("project_connections", False) as client:
        project = _stored_project(db_uri, {"connections": {"copilot": binding}})
        session = SqlAlchemyConversationStore(db_uri).create_conversation(
            agent_id=AGENT_ID, project_id=project, labels=routed_labels("copilot+isolated", CID)
        )

        async def launch(launch_args: list[str]) -> Any:
            path = f"/v1/sessions/{session.id}"
            patched = await client.patch(path, json={"terminal_launch_args": launch_args})
            assert patched.status_code == 200, patched.text
            stored = (await client.get(path)).json()
            served = ("/v1/info", f"/v1/projects/{project}")
            return await start(
                labels=stored["labels"],
                launch_args=stored["terminal_launch_args"],
                project_id=stored["project_id"],
                answers={path: (await client.get(path)).json() for path in served},
            )

        assert "--banner" in (await launch(["--banner"])).args
        if enforce:
            with pytest.raises(ProjectConnectionError, match="the launch argument --connect"):
                await launch(["--connect", "task-1"])
        else:
            assert "--connect" in (await launch(["--connect", "task-1"])).args


@pytest.mark.parametrize("connected", [True, False])
@pytest.mark.parametrize("harness", ["copilot", "acp:copilot-cli"])
async def test_a_session_on_auto_names_the_connections_default(
    harness: str,
    connected: bool,
    make_client: Callable[[str, bool], httpx.AsyncClient],  # noqa: F811
    db_uri: str,
) -> None:
    """``auto`` in the agent file, then picked for the session."""
    binding = {"source": "managed", "connection_id": CID, "enforce": False}
    config = {"connections": {"copilot": binding} if connected else {}}
    spec = f"""spec_version: 1
name: helper
executor:
  type: omnigent
  model: auto
  config:
    harness: {harness}
prompt: Help.
"""
    offered = [{"id": "small"}, {"id": "large", "default": True}]
    connection = SimpleNamespace(effective_models=lambda: offered)
    async with make_client("project_connections", False) as client:
        client._transport.app.state.managed_connections_store = SimpleNamespace(
            get=lambda _id, user_id: connection
        )
        created = await post_session_bundle(
            client.post,
            "/v1/sessions",
            bundle_files({"config.yaml": spec.encode()}),
            metadata={"project_id": _stored_project(db_uri, config)},
        )
        assert created.status_code == 201, created.text
        path = f"/v1/sessions/{created.json()['session_id']}"

        shown = "large" if connected else "auto"
        session = (await client.get(path)).json()
        # An ACP agent keeps its own model setting: the web labels the default row.
        in_file = shown if harness == "copilot" else None
        assert (session["llm_model"], session["model_override"]) == (in_file, None)
        for auto in ("auto", "Auto"):
            picked = await client.patch(path, json={"model_override": auto})
            assert picked.status_code == 200, picked.text
            shown = "large" if connected else auto
            assert (await client.get(path)).json()["model_override"] == shown
