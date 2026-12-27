"""The background title of a session uses the model access of the session itself."""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from dataclasses import replace
from functools import partial
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml

from omnigent.inner.sdk_connection_handoff import take_handoff
from omnigent.project_connections import (
    ENFORCED_FAMILIES_LABEL_KEY,
    ENFORCED_FAMILIES_UNREAD,
    ProjectConnectionError,
)
from omnigent.runner import app as runner_app
from omnigent.runner import harness_connection
from omnigent.runner.background_titles import BackgroundTitleContext
from omnigent.runner.managed_connection_delivery import DeliveredConnection
from omnigent.runner.resource_registry import SessionResourceRegistry
from omnigent.runtime.launch_contributions import (
    forget_session,
    note_session_labels,
    prepare_session,
)
from omnigent.spec.types import AgentSpec, ExecutorSpec
from tests._helpers.managed_route import SERVER_URL, forget_sessions, routed_labels
from tests._helpers.providers import isolate_provider_resolution
from tests.runner.conftest import _runner_client

CID = "0123456789abcdef0123456789abcdef"
KEY = "sk-fixture-1234567890"
MODELS = (
    {"id": "gpt-5", "default": True, "families": ["codex"]},
    {"id": "claude-sonnet", "default": True, "families": ["claude"]},
)
DELIVERED = DeliveredConnection(
    CID, "https://gateway.example.com/v1", KEY, MODELS, "https://gateway.example.com/anthropic"
)
FAMILY = {
    "claude-sdk": "claude",
    "claude-native": "claude",
    "codex": "codex",
    "codex-native": "codex",
}
HOST = "the host's own model access"
CONNECTION = "the project's connection"


class _Worker:
    """An SDK harness worker that answers a title and says which access it was started with."""

    def __init__(self, env: dict[str, str], used: list[str]) -> None:
        self._env, self._used = env, used
        self.status_code = 200

    def stream(self, _method: str, _url: str, **_kwargs: Any) -> _Worker:
        handoff = take_handoff(dict(self._env))
        if handoff is not None:
            assert KEY in handoff.env.values()
        self._used.append(HOST if handoff is None else CONNECTION)
        return self

    async def __aenter__(self) -> _Worker:
        return self

    async def __aexit__(self, *_args: object) -> None:
        return None

    async def aiter_lines(self) -> Any:
        yield f"data: {json.dumps({'type': 'response.output_text.delta', 'delta': 'A title'})}"
        yield f"data: {json.dumps({'type': 'response.completed'})}"


class _Workers:
    def __init__(self, used: list[str]) -> None:
        self._used = used

    async def get_client(self, _key: str, _harness: str, env: dict[str, str]) -> _Worker:
        return _Worker(env, self._used)

    async def release(self, _key: str) -> None:
        return None


@pytest.fixture(autouse=True)
def _clean() -> Iterator[None]:
    yield
    forget_sessions()


@pytest.fixture(autouse=True)
def host_config(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    monkeypatch.setenv("RUNNER_SERVER_URL", SERVER_URL)
    return isolate_provider_resolution(monkeypatch, tmp_path / "config") / "config.yaml"


async def _title(
    monkeypatch: pytest.MonkeyPatch,
    harness: str,
    labels: dict[str, str],
    *,
    initialized: bool = True,
    delivered: DeliveredConnection | None = DELIVERED,
    session_status: int = 200,
    project: dict[str, Any] | None = None,
    closed_during: str = "",
) -> tuple[list[str], httpx.Response]:
    """Ask for the title of a session; the model accesses it was sent over, and the answer.

    :param labels: The session's labels, as its init or else the server names them.
    :param delivered: The connection; ``None`` when its key is refused.
    :param project: The session's project as the server has it.
    :param closed_during: What the title waits for when the session is closed: the
        connection's ``"key"`` or the agent's ``"spec"``.
    """
    session_id, used = uuid.uuid4().hex, []

    async def on_host_login(_context: BackgroundTitleContext) -> str:
        used.append(HOST)
        return "A title"

    for native in ("claude_native", "codex_native"):
        monkeypatch.setattr(
            f"omnigent.runner.background_titles.{native}.generate_background_title", on_host_login
        )

    async def fetch(_connection_id: str, **_kwargs: Any) -> DeliveredConnection:
        if closed_during == "key":
            forget_session(session_id)
        if delivered is None:
            raise ProjectConnectionError("The key was declined.")
        return delivered

    monkeypatch.setattr(
        harness_connection,
        "prepare_route",
        partial(harness_connection.prepare_route, fetch=fetch),
    )

    async def resolve(_agent_id: str, _session_id: str | None = None) -> AgentSpec:
        if closed_during == "spec":
            forget_session(session_id)
        executor = ExecutorSpec(type="omnigent", config={"harness": harness})
        return AgentSpec(spec_version=1, name="agent", instructions="Help.", executor=executor)

    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/info":
            return httpx.Response(200, json={"features": {"project_connections": True}})
        if request.url.path == f"/v1/sessions/{session_id}":
            body = {"id": session_id, "agent_id": "a1", "created_at": 1, "labels": labels}
            body["project_id"] = "p1" if project else None
            return httpx.Response(session_status, json=body if session_status == 200 else {})
        if request.url.path == "/v1/projects/p1":
            return httpx.Response(200, json=project)
        return httpx.Response(200, json={})

    if initialized:
        note_session_labels(session_id, labels)
        await prepare_session(session_id, harness)
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(answer), base_url=SERVER_URL
    ) as server_client:
        app = runner_app.create_runner_app(
            process_manager=_Workers(used),  # type: ignore[arg-type]
            spec_resolver=resolve,
            server_client=server_client,
            resource_registry=SessionResourceRegistry(terminal_registry=None),
        )
        async with _runner_client(app) as client:
            response = await client.post(
                f"/v1/sessions/{session_id}/background-title",
                json={"prompt": "look into the timeout", "agent_id": "a1"},
            )
    return used, response


@pytest.mark.parametrize("initialized", [True, False], ids=["initialized", "forgotten"])
@pytest.mark.parametrize("enforced", [True, False], ids=["enforced", "optional"])
@pytest.mark.parametrize("harness", FAMILY)
async def test_the_title_of_a_session_on_a_connection_uses_the_connection(
    harness: str, enforced: bool, initialized: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    used, response = await _title(
        monkeypatch,
        harness,
        routed_labels(FAMILY[harness], CID),
        initialized=initialized,
        delivered=replace(DELIVERED, enforced=enforced),
    )
    assert used == [CONNECTION], response.text
    assert response.json() == {"status": "generated", "title": "A title"}


@pytest.mark.parametrize("harness", FAMILY)
async def test_no_title_is_made_when_the_connections_key_is_refused(
    harness: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    labels = routed_labels(FAMILY[harness], CID)
    used, response = await _title(monkeypatch, harness, labels, delivered=None)
    assert used == [] and response.is_error


@pytest.mark.parametrize("harness", FAMILY)
@pytest.mark.parametrize(("closed_during", "initialized"), [("key", False), ("spec", True)])
async def test_a_session_that_is_closed_while_its_title_waits_gets_none(
    harness: str, closed_during: str, initialized: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    used, response = await _title(
        monkeypatch,
        harness,
        routed_labels(FAMILY[harness], CID),
        initialized=initialized,
        closed_during=closed_during,
    )
    assert used == [] and response.is_error


@pytest.mark.parametrize("harness", FAMILY)
async def test_no_title_is_made_when_a_forgotten_session_cannot_be_read(
    harness: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The session may be on a connection, which nobody can tell."""
    used, response = await _title(monkeypatch, harness, {}, initialized=False, session_status=404)
    assert used == [] and response.is_error


@pytest.mark.parametrize("harness", FAMILY)
@pytest.mark.parametrize("stamped", ["named", "unread", "forgotten"])
async def test_no_title_leaves_a_connection_that_the_project_enforces(
    harness: str, stamped: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The session has no connection: its project began to enforce one later."""
    family = FAMILY[harness]
    rule = {"named": family, "unread": ENFORCED_FAMILIES_UNREAD}.get(stamped)
    binding = {"source": "managed", "connection_id": CID, "enforce": True}
    used, response = await _title(
        monkeypatch,
        harness,
        {ENFORCED_FAMILIES_LABEL_KEY: rule} if rule else {},
        initialized=rule is not None,
        project={"config": {"connections": {family: binding}}},
    )
    assert used == [] and response.is_error


@pytest.mark.parametrize("harness", FAMILY)
@pytest.mark.parametrize(
    ("labels", "initialized"),
    [({}, True), ({}, False), ({ENFORCED_FAMILIES_LABEL_KEY: "copilot"}, True)],
    ids=["no-project", "forgotten", "another-family-is-enforced"],
)
async def test_a_session_without_a_connection_gets_its_title_as_upstream_makes_it(
    harness: str, labels: dict[str, str], initialized: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    used, response = await _title(monkeypatch, harness, labels, initialized=initialized)
    assert used == [HOST], response.text


@pytest.mark.parametrize(
    ("harness", "expected"),
    [("claude-native", []), ("codex-native", []), ("claude-sdk", [HOST]), ("codex", [HOST])],
)
async def test_a_binding_of_the_sdk_harness_does_not_take_a_native_sessions_title(
    harness: str, expected: list[str], host_config: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An optional connection gives way to the binding in an SDK session, which names it."""
    family = {"base_url": "https://team.example.com/v1", "api_key": "sk-team-1234567890"}
    provider = {
        "kind": "gateway",
        "anthropic": {**family, "models": {"default": "team-claude"}},
        "openai": {**family, "models": {"default": "team-gpt"}},
    }
    bound = {name: {"provider": "team"} for name in ("claude-sdk", "codex")}
    host_config.write_text(
        yaml.safe_dump({"providers": {"team": provider}, "inference": {"harnesses": bound}})
    )
    used, _ = await _title(
        monkeypatch,
        harness,
        routed_labels(FAMILY[harness], CID),
        delivered=replace(DELIVERED, enforced=False),
    )
    assert used == expected


@pytest.mark.parametrize("harness", ["copilot", "copilot-native"])
async def test_a_copilot_session_on_a_connection_gets_no_title(
    harness: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    used, response = await _title(monkeypatch, harness, routed_labels("copilot", CID))
    assert used == [] and response.json()["status"] == "unsupported"
