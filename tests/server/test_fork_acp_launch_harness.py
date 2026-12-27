"""Fork tests: the launch frame and the create check name the session's own ACP agent.

The sessions go through the real routes against a connected host that records its launch
frames.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
import pytest_asyncio
import yaml
from fastapi import FastAPI

from omnigent._fork import patches
from omnigent.errors import OmnigentError
from omnigent.harness_availability import HarnessAvailability
from omnigent.host.frames import (
    HostHelloFrame,
    HostLaunchRunnerFrame,
    HostStatFrame,
    decode_host_frame,
)
from omnigent.inference_config import binding_for_harness
from omnigent.runner import app as runner_app
from omnigent.runner import subagent_work
from omnigent.runner.tool_dispatch import execute_tool
from omnigent.runtime.agent_cache import AgentCache
from omnigent.server.agent_config import edit_agent_bundle
from omnigent.server.app import create_app
from omnigent.server.auth import RESERVED_USER_LOCAL
from omnigent.server.launch_resolver import canonical_harness_override
from omnigent.server.routes import sessions
from omnigent.server.schemas import AgentConfigPatch
from omnigent.spec.types import AgentSpec, ExecutorSpec, ToolsConfig
from omnigent.stores.agent_store.sqlalchemy_store import SqlAlchemyAgentStore
from omnigent.stores.artifact_store.local import LocalArtifactStore
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.file_store.sqlalchemy_store import SqlAlchemyFileStore
from omnigent.stores.host_store import HostStore
from tests._helpers.session import bundle_files
from tests.server.helpers import build_agent_bundle, create_test_agent

patches.install()

_HOST_ID = "7a2b1c9dfe310a4bb2cc56d1a0e47b3c"
_PLACE = {"host_id": _HOST_ID, "workspace": "/example/workspace"}
_EMBEDDED = {"harness": "acp:my-agent", "acp_agent": {"name": "My agent", "command": "my-agent"}}
_READY: dict[str, HarnessAvailability] = {"acp": True, "acp:my-agent": True, "acp:other": True}


@pytest.fixture()
def app(runtime_init: None, db_uri: str, tmp_path: Path) -> FastAPI:
    artifacts = LocalArtifactStore(str(tmp_path / "artifacts"))
    return create_app(
        agent_store=SqlAlchemyAgentStore(db_uri),
        file_store=SqlAlchemyFileStore(db_uri),
        conversation_store=SqlAlchemyConversationStore(db_uri),
        artifact_store=artifacts,
        agent_cache=AgentCache(artifact_store=artifacts, cache_dir=tmp_path / "cache"),
        host_store=HostStore(db_uri),
    )


class _Socket:
    async def send_text(self, data: str) -> None:
        """The registry only queues frames."""


@pytest_asyncio.fixture()
async def launches(app: FastAPI, db_uri: str) -> AsyncIterator[list[HostLaunchRunnerFrame]]:
    """The launch frames a connected host received; it accepts every launch."""
    _report(db_uri, _READY)
    conn = app.state.host_registry.register(
        host_id=_HOST_ID,
        ws=_Socket(),
        hello=HostHelloFrame(version="0.1.0-test", frame_protocol_version=1, name="example"),
        owner=RESERVED_USER_LOCAL,
    )
    received: list[HostLaunchRunnerFrame] = []

    async def answer() -> None:
        while (queued := await conn.outbound_queue.get()) is not None:
            frame = decode_host_frame(queued.data)
            if isinstance(frame, HostStatFrame):
                conn.pending_stats.pop(frame.request_id).set_result(
                    {
                        "status": "ok",
                        "exists": True,
                        "type": "directory",
                        "canonical_path": frame.path,
                        "error": None,
                    }
                )
            elif isinstance(frame, HostLaunchRunnerFrame):
                received.append(frame)
                conn.pending_launches.pop(frame.request_id).set_result(
                    {"status": "launched", "runner_id": "runner_from_host", "error": None}
                )

    task = asyncio.create_task(answer())
    yield received
    conn.outbound_queue.put_nowait(None)
    await asyncio.wait_for(task, timeout=5)


def _report(db_uri: str, states: dict[str, HarnessAvailability]) -> None:
    HostStore(db_uri).upsert_on_connect(
        _HOST_ID, "example", RESERVED_USER_LOCAL, configured_harnesses=states
    )


async def _create(
    client: httpx.AsyncClient,
    route: str,
    config: dict[str, object],
    override: str | None = None,
) -> httpx.Response:
    """Create a session on the host through the JSON or the multipart form of the route."""
    executor = {"type": "omnigent", "config": config}
    if route == "bundle":
        return await client.post(
            "/v1/sessions",
            data={"metadata": json.dumps(_PLACE)},
            files={
                "bundle": (
                    "agent.tar.gz",
                    build_agent_bundle(name="example-agent", executor=executor),
                    "application/gzip",
                )
            },
        )
    agent = await create_test_agent(client, executor=executor)
    body = {"agent_id": agent["id"], **_PLACE}
    if override is not None:
        body["harness_override"] = override
    return await client.post("/v1/sessions", json=body)


@pytest.mark.parametrize(
    ("route", "config", "override", "sent"),
    [
        ("json", {"harness": "acp:my-agent"}, None, "acp:my-agent"),
        ("bundle", {"harness": "acp:my-agent"}, None, "acp:my-agent"),
        ("json", {"harness": "acp:my-agent"}, "acp:other", "acp:other"),
        ("json", {"harness": "claude-sdk"}, "acp:my-agent", "acp:my-agent"),
        # The command is in the spec, so the host's config need not list the agent.
        ("json", _EMBEDDED, None, "acp"),
        ("bundle", _EMBEDDED, None, "acp"),
        ("json", {"harness": "acp"}, None, "acp"),
    ],
)
async def test_a_new_sessions_launch_names_its_acp_agent(
    client: httpx.AsyncClient,
    launches: list[HostLaunchRunnerFrame],
    route: str,
    config: dict[str, object],
    override: str | None,
    sent: str,
) -> None:
    response = await _create(client, route, config, override)

    assert response.status_code == 201, response.text
    assert [frame.harness for frame in launches] == [sent]


@pytest.mark.parametrize("route", ["json", "bundle"])
async def test_an_embedded_agent_is_not_judged_by_the_hosts_agent_of_the_same_name(
    client: httpx.AsyncClient,
    db_uri: str,
    launches: list[HostLaunchRunnerFrame],
    route: str,
) -> None:
    _report(db_uri, {**_READY, "acp:my-agent": "binary-missing"})

    response = await _create(client, route, _EMBEDDED)

    assert response.status_code == 201, response.text
    assert [frame.harness for frame in launches] == ["acp"]


@pytest.mark.parametrize(("config", "created"), [(_EMBEDDED, 1), ({"harness": "acp:my-agent"}, 0)])
async def test_only_a_sub_agent_from_the_hosts_config_needs_the_hosts_program(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, config: dict[str, object], created: int
) -> None:
    entry = {"name": "My agent", "command": str(tmp_path / "not-installed")}
    (tmp_path / "config.yaml").write_text(yaml.safe_dump({"acp": {"agents": [entry]}}))
    monkeypatch.setenv("OMNIGENT_CONFIG_HOME", str(tmp_path))
    monkeypatch.setattr(runner_app, "get_session_agent_id", lambda _session_id: "ag_parent")
    worker = AgentSpec(
        spec_version=1, name="worker", executor=ExecutorSpec(type="omnigent", config=config)
    )
    parent = AgentSpec(
        spec_version=1, name="parent", tools=ToolsConfig(agents=["worker"]), sub_agents=[worker]
    )
    creates = 0

    async def answer(request: httpx.Request) -> httpx.Response:
        nonlocal creates
        if request.url.path.endswith("/child_sessions"):
            return httpx.Response(200, json={"data": []})
        if request.url.path == "/v1/sessions":
            creates += 1
            return httpx.Response(201, json={"id": "conv_child"})
        return httpx.Response(200, json={})

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(answer), base_url="http://server"
    ) as server_client:
        try:
            await execute_tool(
                tool_name="sys_session_send",
                arguments=json.dumps(
                    {"agent": "worker", "title": "task", "args": {"input": "hi"}}
                ),
                server_client=server_client,
                conversation_id="conv_parent_acp",
                agent_spec=parent,
                session_inbox=asyncio.Queue(),
            )
        finally:
            subagent_work._session_inboxes_ref.pop("conv_parent_acp", None)

    assert creates == created


async def test_a_later_launch_names_the_acp_agent_and_the_snapshot_stays_short(
    client: httpx.AsyncClient,
    app: FastAPI,
    db_uri: str,
    launches: list[HostLaunchRunnerFrame],
) -> None:
    agent = await create_test_agent(
        client, executor={"type": "omnigent", "config": {"harness": "acp:my-agent"}}
    )
    created = (await client.post("/v1/sessions", json={"agent_id": agent["id"]})).json()

    response = await client.post(
        f"/v1/hosts/{_HOST_ID}/runners",
        json={"session_id": created["id"], "workspace": _PLACE["workspace"]},
    )

    assert response.status_code < 300, response.text
    # A message to a session whose runner is gone starts the next one this way.
    store = SqlAlchemyConversationStore(db_uri)
    registry = app.state.host_registry
    conv = store.get_conversation(created["id"])
    assert conv is not None
    await sessions._launch_runner_on_host(conv, store, registry, registry.get(_HOST_ID))
    assert [frame.harness for frame in launches] == ["acp:my-agent"] * 2
    # The web offers the ACP controls by this name.
    assert created["harness"] == "acp"


# What a host reports that has the built-in GitHub Copilot and no agents in its config.
_BUILT_IN_ONLY: dict[str, HarnessAvailability] = {
    "acp": True,
    "acp:copilot-cli": True,
    "no-configured-agent:acp": False,
}


@pytest.mark.parametrize("route", ["json", "bundle"])
@pytest.mark.parametrize(
    ("config", "created"),
    [({"harness": "acp"}, False), ({"harness": "acp:copilot-cli"}, True), (_EMBEDDED, True)],
    ids=["unnamed", "named", "embedded"],
)
async def test_an_agent_that_names_no_acp_agent_is_refused_before_it_starts(
    client: httpx.AsyncClient,
    db_uri: str,
    launches: list[HostLaunchRunnerFrame],
    route: str,
    config: dict[str, object],
    created: bool,
) -> None:
    _report(db_uri, _BUILT_IN_ONLY)

    response = await _create(client, route, config)

    assert response.status_code == (201 if created else 412), response.text
    assert len(launches) == created
    if not created:
        message = response.json()["error"]["message"]
        assert "acp:copilot-cli" in message and "omni setup" in message


async def test_a_later_launch_on_such_a_host_is_refused_too(
    client: httpx.AsyncClient, app: FastAPI, launches: list[HostLaunchRunnerFrame]
) -> None:
    agent = await create_test_agent(
        client, executor={"type": "omnigent", "config": {"harness": "acp"}}
    )
    created = (await client.post("/v1/sessions", json={"agent_id": agent["id"]})).json()
    app.state.host_registry.get(_HOST_ID).hello.configured_harnesses = _BUILT_IN_ONLY

    response = await client.post(
        f"/v1/hosts/{_HOST_ID}/runners",
        json={"session_id": created["id"], "workspace": _PLACE["workspace"]},
    )

    assert response.status_code == 412, response.text
    assert "acp:copilot-cli" in response.json()["error"]["message"]
    assert launches == []


@pytest.mark.parametrize("route", ["json", "bundle"])
@pytest.mark.parametrize("state", ["binary-missing", False])
async def test_the_create_check_uses_the_state_of_the_sessions_own_agent(
    client: httpx.AsyncClient,
    db_uri: str,
    launches: list[HostLaunchRunnerFrame],
    route: str,
    state: HarnessAvailability,
) -> None:
    _report(db_uri, {**_READY, "acp:my-agent": state})

    refused = await _create(client, route, {"harness": "acp:my-agent"})

    assert refused.status_code == 412, refused.text
    assert "acp:my-agent" in refused.json()["error"]["message"]
    assert launches == []


@pytest.mark.parametrize("config", [{"harness": "acp:my-agent"}, _EMBEDDED])
async def test_a_host_that_does_not_report_the_agent_keeps_its_answer_for_acp(
    client: httpx.AsyncClient,
    db_uri: str,
    launches: list[HostLaunchRunnerFrame],
    config: dict[str, object],
) -> None:
    _report(db_uri, {"acp": True})

    response = await _create(client, "json", config)

    assert response.status_code == 201, response.text
    assert len(launches) == 1


def test_an_older_host_accepts_the_full_id(monkeypatch: pytest.MonkeyPatch) -> None:
    from omnigent.onboarding import acp_auth, harness_readiness

    agent = acp_auth.AcpAgentEntry(slug="my-agent", name="My agent", command="my-agent")
    monkeypatch.setattr(acp_auth, "acp_agents", lambda *_args: [agent])
    upstream = next(
        patches.original_of(patch)
        for patch in patches.PATCHES
        if patch.attr == "harness_is_configured"
    )

    assert harness_readiness.__name__ == upstream.__module__
    assert upstream("acp:my-agent") is True
    provider = {"kind": "gateway", "base_url": "https://models.example.test"}
    config: dict[str, object] = {
        "providers": {"example": provider},
        "inference": {"harnesses": {"acp": {"provider": "example"}}},
    }
    assert binding_for_harness(config, "acp:my-agent") == binding_for_harness(config, "acp")
    assert binding_for_harness(config, "acp") is not None


@pytest.mark.parametrize(
    ("harness", "accepted"), [("acp:copilot-cli--review", True), ("acp:copilot-cli---x", False)]
)
def test_the_server_accepts_the_id_of_a_variant(harness: str, accepted: bool) -> None:
    config = b"spec_version: 1\nname: example\nexecutor:\n  config:\n    harness: claude-sdk\n"
    with contextlib.nullcontext() if accepted else pytest.raises(OmnigentError):
        assert canonical_harness_override(harness) == harness
    with contextlib.nullcontext() if accepted else pytest.raises(OmnigentError):
        _, spec = edit_agent_bundle(
            bundle_files({"config.yaml": config}), AgentConfigPatch(harness=harness)
        )
        assert spec.executor.config["harness"] == harness
