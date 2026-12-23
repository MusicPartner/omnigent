"""Fork: a Codex native session on a managed connection resumes on the managed provider.

The managed provider override follows the login's own ``model_provider`` pin, and Codex
refuses a provider change on resume, so every rollout the runner writes or clones for a
managed session must name the managed provider (W-366).
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest

from omnigent._fork import project_connection_native
from omnigent.entities.session_resources import SessionResourceView
from omnigent.harnesses.codex_native import bridge as codex_native_bridge
from omnigent.project_connections import (
    MANAGED_CONNECTION_LABEL_KEY,
    PROJECT_CONNECTION_LABEL_KEY,
    ProjectConnectionError,
)
from omnigent.runner import app as runner_app_mod
from omnigent.runner.managed_connection_delivery import (
    CODEX_KEY_ENV,
    CODEX_PROVIDER_ID,
    DeliveredConnection,
)
from omnigent.runner.resource_registry import SessionResourceRegistry
from omnigent.spec.types import AgentSpec, ExecutorSpec
from omnigent.stores.conversation_store import (
    FORK_SOURCE_EXTERNAL_SESSION_LABEL_KEY,
    FORK_SOURCE_LABEL_KEY,
)

_MANAGED_LABELS = {
    PROJECT_CONNECTION_LABEL_KEY: "codex+isolated",
    MANAGED_CONNECTION_LABEL_KEY: "conn-managed",
}


@pytest.fixture
def codex_runner(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Isolate bridge state and runner env; returns the workspace."""
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    monkeypatch.setattr(codex_native_bridge, "_BRIDGE_ROOT", tmp_path / "codex-bridge")
    monkeypatch.setenv("OMNIGENT_RUNNER_WORKSPACE", str(workspace))
    monkeypatch.setenv("RUNNER_SERVER_URL", "http://ap.example")
    monkeypatch.delenv("DATABRICKS_CONFIG_PROFILE", raising=False)
    monkeypatch.setattr("omnigent.runner._entry._make_auth_token_factory", lambda: None)
    return workspace


async def _launch(
    session_id: str,
    snapshot: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    *,
    refusal: Exception | None = None,
    fetch: Any = None,
    built: list[tuple[dict[str, Any], Any]] | None = None,
) -> list[str | None]:
    """Run ``_auto_create_codex_terminal`` with fakes; returns the providers sent to resume.

    :param refusal: Raised in place of the fetched connection.
    :param fetch: Replaces the fake fetch.
    :param built: Receives each app-server build: its arguments and the server.
    """
    import omnigent.harnesses.codex_native.app_server as codex_app_mod
    import omnigent.runner.native.orchestration as orchestration_mod

    class _ServerClient:
        async def get(self, url: str, **kwargs: Any) -> httpx.Response:
            del kwargs
            body = {"data": [], "has_more": False} if url.endswith("/items") else snapshot
            return httpx.Response(200, json=body, request=httpx.Request("GET", url))

        async def patch(self, url: str, **kwargs: Any) -> httpx.Response:
            del kwargs
            return httpx.Response(200, json={}, request=httpx.Request("PATCH", url))

        async def post(self, url: str, **kwargs: Any) -> httpx.Response:
            del kwargs
            return httpx.Response(202, json={}, request=httpx.Request("POST", url))

    async def _noop(*_args: Any, **_kwargs: Any) -> None:
        return None

    async def _fetch(connection_id: str, **kwargs: Any) -> DeliveredConnection:
        del kwargs
        if refusal is not None:
            raise refusal
        return DeliveredConnection(
            connection_id, "https://gateway.example.com/v1/model-router", "lc-test-key"
        )

    def _build_server(**kwargs: Any) -> Any:
        server = SimpleNamespace(
            codex_path="/opt/codex/bin/codex",
            codex_cli_version=None,
            env={"OPENAI_API_KEY": "host-key"},
            codex_home=kwargs["codex_home"],
            listen_url=None,
            config_overrides=[],
            proc=SimpleNamespace(returncode=None),
            start=_noop,
            close=_noop,
        )
        if built is not None:
            built.append((kwargs, server))
        return server

    providers: list[str | None] = []

    async def _preload(transport: str, thread_id: str, **kwargs: Any) -> None:
        del transport, thread_id
        providers.append(kwargs.get("model_provider"))

    class _Registry(SessionResourceRegistry):
        async def launch_auxiliary_terminal(self, *, session_id: str, **kwargs: Any) -> Any:
            del kwargs
            return SessionResourceView(
                id="terminal_codex_main", type="terminal", session_id=session_id, name="Codex"
            )

    monkeypatch.setattr(project_connection_native, "fetch_managed_connection", fetch or _fetch)
    monkeypatch.setattr(codex_app_mod, "build_codex_native_server", _build_server)
    monkeypatch.setattr(codex_app_mod, "preload_codex_thread_for_resume", _preload)
    monkeypatch.setattr(runner_app_mod, "_codex_forward_known_thread", _noop)
    agent_spec = AgentSpec(
        spec_version=1,
        name="codex",
        executor=ExecutorSpec(
            type="omnigent", config={"harness": "codex-native", "model": "gpt-5-default"}
        ),
    )
    try:
        await runner_app_mod._auto_create_codex_terminal(
            session_id,
            _Registry(),  # type: ignore[arg-type]
            lambda _sid, _evt: None,
            agent_spec=agent_spec,
            server_client=_ServerClient(),  # type: ignore[arg-type]
        )
    finally:
        runner_app_mod._AUTO_FORWARDER_TASKS.pop(session_id, None)
        runner_app_mod._AUTO_CODEX_APP_SERVERS.pop(session_id, None)
        orchestration_mod._AUTO_CODEX_BRIDGE_DIRS.pop(session_id, None)
    return providers


def _rollout_provider(session_id: str, thread_id: str) -> str:
    home = codex_native_bridge.codex_home_for_bridge_dir(
        codex_native_bridge.bridge_dir_for_bridge_id(session_id)
    )
    (rollout,) = home.glob(f"sessions/**/rollout-*-{thread_id}.jsonl")
    return json.loads(rollout.read_text().splitlines()[0])["payload"]["model_provider"]


async def test_restarted_managed_session_resumes_on_managed_provider(
    codex_runner: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A restart after a connection switch: the refreshed rollout and the resume name it."""
    del codex_runner
    session_id = "b2c4e6a8d0f1435c9e7a5b3d1f2e4c6a"
    thread_id = "019e96aa-0be2-7343-8d3b-6f914d6093b2"
    snapshot = {"external_session_id": thread_id, "labels": _MANAGED_LABELS}

    providers = await _launch(session_id, snapshot, monkeypatch)

    assert providers == [CODEX_PROVIDER_ID]
    assert _rollout_provider(session_id, thread_id) == CODEX_PROVIDER_ID


async def test_the_key_reaches_only_the_app_servers_environment(
    codex_runner: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    del codex_runner
    built: list[tuple[dict[str, Any], Any]] = []
    session_id = "c3d5f7b9e1a2446dae8b6c4e2a3f5d7b"
    thread_id = "019e96aa-0be2-7343-8d3b-6f914d6093b3"
    snapshot = {
        "external_session_id": thread_id,
        "labels": _MANAGED_LABELS,
        "model_override": "gpt-unlisted",
    }
    catalog = AsyncMock(return_value=None)
    monkeypatch.setattr("omnigent.harnesses.codex_native.app_server.codex_launch_models", catalog)

    await _launch(session_id, snapshot, monkeypatch, built=built)

    # The login's own model list has no say over the connection's models.
    catalog.assert_not_awaited()
    ((arguments, server),) = built
    assert "lc-test-key" not in repr(arguments)
    overrides = arguments["extra_config_overrides"]
    pins = [entry for entry in overrides if entry.startswith("model_provider=")]
    # Codex keeps the last of a repeated override.
    assert 'model="gpt-unlisted"' in overrides
    assert pins[-1] == f'model_provider="{CODEX_PROVIDER_ID}"'
    assert server.env[CODEX_KEY_ENV] == "lc-test-key"
    assert "OPENAI_API_KEY" not in server.env
    assert server.drop_credential_files is True


async def test_a_launch_without_its_key_is_refused_before_an_app_server_exists(
    codex_runner: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    del codex_runner
    built: list[tuple[dict[str, Any], Any]] = []
    session_id = "d4e6a8c0f2b3557ebf9c7d5f3b4a6e8c"
    thread_id = "019e96aa-0be2-7343-8d3b-6f914d6093b4"
    snapshot = {"external_session_id": thread_id, "labels": _MANAGED_LABELS}

    with pytest.raises(ProjectConnectionError, match="unreachable"):
        await _launch(
            session_id,
            snapshot,
            monkeypatch,
            refusal=ProjectConnectionError("the server is unreachable"),
            built=built,
        )

    assert built == []


async def test_managed_fork_clone_is_restamped_to_managed_provider(
    codex_runner: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A clone of a thread recorded on the login's provider resumes on the managed one."""
    del codex_runner
    session_id = "8aedf63f5e4046ae21b35fec5b35da51"
    source_id = "f143372bb481f9e85ffe3415f56f7450"
    source_thread = "019e96aa-0be2-7343-8d3b-6f914d60936c"
    source_home = codex_native_bridge.codex_home_for_bridge_dir(
        codex_native_bridge.bridge_dir_for_bridge_id(source_id)
    )
    rollout_dir = source_home / "sessions" / "2026" / "06" / "05"
    rollout_dir.mkdir(parents=True)
    (rollout_dir / f"rollout-2026-06-05T15-23-07-{source_thread}.jsonl").write_text(
        json.dumps(
            {
                "type": "session_meta",
                "payload": {"id": source_thread, "cwd": "/old/dir", "model_provider": "openai"},
            }
        )
        + "\n"
    )
    snapshot = {
        "external_session_id": None,
        "labels": {
            **_MANAGED_LABELS,
            FORK_SOURCE_LABEL_KEY: source_id,
            FORK_SOURCE_EXTERNAL_SESSION_LABEL_KEY: source_thread,
        },
    }

    providers = await _launch(session_id, snapshot, monkeypatch)

    assert providers == [CODEX_PROVIDER_ID]
    clone_home = codex_native_bridge.codex_home_for_bridge_dir(
        codex_native_bridge.bridge_dir_for_bridge_id(session_id)
    )
    (cloned,) = clone_home.glob("sessions/**/rollout-*.jsonl")
    meta = json.loads(cloned.read_text().splitlines()[0])["payload"]
    assert meta["model_provider"] == CODEX_PROVIDER_ID
    assert meta["id"] != source_thread
