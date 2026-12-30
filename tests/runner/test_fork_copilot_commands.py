"""The runner's ``/compact``, ``/clear`` and mode change for GitHub Copilot's three forms."""

from __future__ import annotations

import asyncio
import json
import uuid
from pathlib import Path
from typing import Any

import pytest

from omnigent._fork import copilot_import, copilot_native_status
from omnigent._fork import copilot_native_hook_watch as hook_watch
from omnigent._fork.copilot_commands import recording_to_resume
from omnigent._fork.copilot_mode_report import MODE_FRAME
from omnigent._fork.unattended import EXECUTION, LABEL, MODE
from omnigent.harnesses.copilot_native import bridge
from omnigent.runner import app as runner_app
from omnigent.runner import create_runner_app
from omnigent.runtime import launch_contributions
from tests.runner.conftest import (
    _build_app_for_spec,
    _FakeProcessManager,
    _runner_client,
    _ScriptedHarnessClient,
    _spec_resolver_returning,
    _sse,
)
from tests.runner.helpers import NullServerClient
from tests.runner.native_helpers import _harness_spec

pytestmark = pytest.mark.asyncio


@pytest.fixture(autouse=True)
def _copilot_over_acp(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("OMNIGENT_CONFIG_HOME", str(tmp_path))
    (tmp_path / "config.yaml").write_text(
        "acp:\n  agents:\n    - {name: copilot-cli, command: copilot --acp}\n"
    )


async def _create(client: Any) -> str:
    session_id = uuid.uuid4().hex
    created = await client.post(
        "/v1/sessions", json={"session_id": session_id, "agent_id": uuid.uuid4().hex}
    )
    assert created.status_code == 201, created.text
    return session_id


async def test_compact_runs_as_a_turn_of_the_sdk_session() -> None:
    harness = _ScriptedHarnessClient(
        [
            _sse({"type": "response.created", "response": {"id": "resp_1"}}),
            _sse({"type": "response.completed", "response": {"id": "resp_1"}}),
        ]
    )
    spec = _harness_spec("copilot")

    async def resolve(_agent_id: str, session_id: str | None = None) -> Any:
        del session_id
        return spec

    app = create_runner_app(
        process_manager=_FakeProcessManager(harness),  # type: ignore[arg-type]
        spec_resolver=resolve,
        server_client=NullServerClient(),  # type: ignore[arg-type]
    )
    async with _runner_client(app) as client:
        session_id = await _create(client)
        answer = await client.post(f"/v1/sessions/{session_id}/events", json={"type": "compact"})
        async with asyncio.timeout(5):
            while not harness.posted_bodies:
                await asyncio.sleep(0.02)

    assert answer.status_code == 200, answer.text
    assert len(harness.posted_bodies) == 1
    assert '"/compact"' in json.dumps(harness.posted_bodies[0])


@pytest.mark.parametrize("harness", ["copilot", "claude-sdk"])
async def test_compact_does_not_ask_for_another_model_than_the_live_worker_has(
    monkeypatch: pytest.MonkeyPatch, harness: str
) -> None:
    """Another model replaces the worker, and with it the conversation to compact."""
    model_env = f"HARNESS_{harness.upper().replace('-', '_')}_MODEL"
    build = runner_app._build_spawn_env_from_spec

    def with_default(*args: Any, model_override: str | None = None, **kwargs: Any) -> Any:
        # As a project's connection does: its default stands where nobody chose a model.
        env = build(*args, model_override=model_override, **kwargs)
        return {**(env or {}), model_env: model_override or "default-model"}

    monkeypatch.setattr(runner_app, "_build_spawn_env_from_spec", with_default)
    turn = [
        _sse({"type": "response.created", "response": {"id": "resp_1"}}),
        _sse({"type": "response.completed", "response": {"id": "resp_1"}}),
    ]
    worker = _ScriptedHarnessClient(turn)
    manager = _FakeProcessManager(worker)
    app = create_runner_app(
        process_manager=manager,  # type: ignore[arg-type]
        spec_resolver=await _spec_resolver_returning(_harness_spec(harness)),
        server_client=NullServerClient(),  # type: ignore[arg-type]
    )
    message = {
        "type": "message",
        "role": "user",
        "content": [{"type": "input_text", "text": "hi"}],
        "model_override": "picked-model",
    }
    asked: list[str | None] = []
    async with _runner_client(app) as client:
        session_id = await _create(client)
        for count, event in enumerate((message, {"type": "compact"}, message), start=1):
            await client.post(f"/v1/sessions/{session_id}/events", json=event)
            async with asyncio.timeout(5):
                while len(worker.posted_bodies) < count or manager.has_active_turn(session_id):
                    await asyncio.sleep(0.02)
            asked.append((manager.get_client_calls[-1][2] or {}).get(model_env))

    assert asked == ["picked-model", None, "picked-model"]


@pytest.mark.parametrize(
    ("failure", "status"), [(None, 200), (RuntimeError("the terminal is busy"), 503)]
)
async def test_compact_is_typed_into_the_terminal(
    monkeypatch: pytest.MonkeyPatch, failure: Exception | None, status: int
) -> None:
    typed: list[tuple[Path, str, bool]] = []

    def inject(bridge_dir: Path, *, content: str, opens_turn: bool = True) -> None:
        if failure is not None:
            raise failure
        typed.append((bridge_dir, content, opens_turn))

    async def terminal_ready(*_args: Any, **_kwargs: Any) -> bool:
        return True

    monkeypatch.setattr(bridge, "inject_user_message", inject)
    monkeypatch.setattr(runner_app, "_launch_native_terminal", terminal_ready)
    app, _ = await _build_app_for_spec(_harness_spec("copilot-native"))
    async with _runner_client(app) as client:
        session_id = await _create(client)
        answer = await client.post(f"/v1/sessions/{session_id}/events", json={"type": "compact"})

    assert answer.status_code == status, answer.text
    folder = bridge.bridge_dir_for_session_id(session_id)
    assert typed == ([] if failure else [(folder, "/compact", False)])


@pytest.mark.parametrize(
    ("harness", "marked", "status"),
    [
        ("copilot", True, 200),
        ("acp:copilot-cli", True, 200),
        # An older server does not continue the work in a new session.
        ("copilot", False, 204),
        ("openai-agents", True, 204),
    ],
)
async def test_clear_releases_a_client_that_reads_the_chat_again(
    harness: str, marked: bool, status: int
) -> None:
    app, processes = await _build_app_for_spec(_harness_spec(harness))
    body = {"type": "clear", **({"continue_in_new_session": True} if marked else {})}
    async with _runner_client(app) as client:
        session_id = await _create(client)
        answer = await client.post(f"/v1/sessions/{session_id}/events", json=body)

    assert answer.status_code == status, answer.text
    assert (session_id in processes.released) is (status == 200)


@pytest.mark.parametrize(
    ("elsewhere", "written", "busy", "taken"),
    [
        # /clear from the web: Copilot still writes the session's own recording.
        (False, False, False, False),
        # /clear in the terminal, before and after the first message behind it.
        (True, False, False, False),
        (True, True, False, False),
        # /resume in the terminal, to what another chat goes on with.
        (True, True, False, True),
        (False, False, True, False),
    ],
)
async def test_clear_ends_the_terminal_and_names_what_copilot_wrote_since(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    elsewhere: bool,
    written: bool,
    busy: bool,
    taken: bool,
) -> None:
    running = [True]

    async def end() -> None:
        running.clear()

    monkeypatch.setattr(bridge, "_BRIDGE_ROOT", tmp_path / "bridge")
    monkeypatch.setenv("OMNIGENT_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("COPILOT_HOME", str(tmp_path))
    app, _ = await _build_app_for_spec(_harness_spec("copilot-native"))
    own, new = tmp_path / "own", tmp_path / "session-state" / str(uuid.uuid4())
    for folder in (own, new):
        folder.mkdir(parents=True)
    if written:
        (new / "events.jsonl").touch()
    async with _runner_client(app) as client:
        session_id = await _create(client)
        bridge_dir = bridge.bridge_dir_for_session_id(session_id)
        bridge_dir.mkdir(parents=True, exist_ok=True)
        if taken:
            assert copilot_import.release_recording(new.name, "conv_before")
            assert copilot_import.claim_recording("conv_other", new.name, "conv_before")
        session = copilot_native_status._Session(log=(own / "events.jsonl", bridge_dir))
        if busy:
            session.begin()
        lock = (new if elsewhere else own) / "inuse.7.lock"
        lock.touch()
        watch = hook_watch._Watch([], set(), locks={lock.name: lock}, began=0.0)
        monkeypatch.setitem(copilot_native_status._sessions, session_id, session)
        monkeypatch.setitem(hook_watch._watches, bridge_dir, watch)
        monkeypatch.setitem(
            hook_watch._terminals, bridge_dir, hook_watch._Terminal(lambda: bool(running), end)
        )
        answer = await client.post(
            f"/v1/sessions/{session_id}/events",
            json={"type": "clear", "continue_in_new_session": True},
        )
        marker = bridge_dir / hook_watch.CONTINUED_FILE
        assert marker.exists() is not busy
        if not busy:
            # The server then names the new chat to the command line of the old one.
            named = {"type": "clear", "continued_from": session_id}
            await client.post(f"/v1/sessions/{await _create(client)}/events", json=named)
            assert await hook_watch.continued_chat(session_id) not in (None, session_id)

    assert answer.status_code == (409 if busy else 200), answer.text
    assert bool(running) is busy
    released = written and not taken
    before_a_message = "" if elsewhere and not written else None
    assert recording_to_resume(answer.text) == (new.name if released else before_a_message)
    assert copilot_import.claim_recording("conv_new", new.name, session_id) is released


async def test_the_runner_posts_the_mode_that_copilot_reports_in_a_turn() -> None:
    posted: list[Any] = []

    class _Server(NullServerClient):
        async def post(self, url: str, **kwargs: Any) -> Any:
            posted.append(kwargs.get("json"))
            return await super().post(url, **kwargs)

    harness = _ScriptedHarnessClient(
        [
            _sse({"type": "response.created", "response": {"id": "resp_1"}}),
            _sse({"type": MODE_FRAME, "permission_mode": "plan"}),
            _sse({"type": MODE_FRAME, "permission_mode": "manual"}),
            _sse({"type": "response.completed", "response": {"id": "resp_1"}}),
        ]
    )

    async def resolve(_agent_id: str, session_id: str | None = None) -> Any:
        del session_id
        return _harness_spec("copilot")

    app = create_runner_app(
        process_manager=_FakeProcessManager(harness),  # type: ignore[arg-type]
        spec_resolver=resolve,
        server_client=_Server(),  # type: ignore[arg-type]
    )

    def modes() -> list[str]:
        kind = "external_permission_mode_change"
        return [
            body["data"]["permission_mode"] for body in posted if body and body.get("type") == kind
        ]

    async with _runner_client(app) as client:
        session_id = await _create(client)
        await client.post(f"/v1/sessions/{session_id}/events", json={"type": "compact"})
        async with asyncio.timeout(5):
            while len(modes()) < 2:
                await asyncio.sleep(0.02)
    assert modes() == ["plan", "manual"]


@pytest.mark.parametrize("harness", ["copilot", "acp:copilot-cli"])
@pytest.mark.parametrize(
    ("changed", "status"),
    [
        ({}, 200),
        ({MODE: "assisted"}, 200),
        # The exact old labels, when the answer to a change was lost.
        ({LABEL: None, MODE: None, EXECUTION: None}, 200),
        ({MODE: "yolo"}, 400),
        ({EXECUTION: "bypass"}, 400),
        ({LABEL: "openai-agents"}, 400),
        ({"team": "core"}, 400),
        (None, 400),
    ],
)
async def test_a_new_mode_waits_for_the_next_client(
    harness: str, changed: dict[str, str | None] | None, status: int
) -> None:
    app, processes = await _build_app_for_spec(_harness_spec(harness))
    before = {"kept": "1", LABEL: harness, MODE: "assisted", EXECUTION: "agent"}
    planned = {LABEL: harness, MODE: "manual", EXECUTION: "plan"}
    labels = None if changed is None else planned | changed
    async with _runner_client(app) as client:
        session_id = await _create(client)
        launch_contributions.note_session_labels(session_id, before)
        answer = await client.post(
            f"/v1/sessions/{session_id}/events",
            json={"type": "permission_mode_change", "labels": labels},
        )
        state = launch_contributions.session_launch_state(session_id)

    accepted = status == 200
    assert answer.status_code == status, answer.text
    assert (session_id in processes.released) is accepted
    assert state is not None
    merged = {k: v for k, v in (before | (labels or {})).items() if v is not None}
    assert dict(state.labels) == (merged if accepted else before)


@pytest.mark.parametrize("busy", [False, True])
async def test_a_new_mode_ends_the_idle_terminal(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, busy: bool
) -> None:
    running = [True]

    async def end() -> None:
        running.clear()

    monkeypatch.setattr(bridge, "_BRIDGE_ROOT", tmp_path / "bridge")
    app, _ = await _build_app_for_spec(_harness_spec("copilot-native"))
    async with _runner_client(app) as client:
        session_id = await _create(client)
        bridge_dir = bridge.bridge_dir_for_session_id(session_id)
        bridge_dir.mkdir(parents=True, exist_ok=True)
        session = copilot_native_status._Session(log=(tmp_path / "events.jsonl", bridge_dir))
        if busy:
            session.begin()
        monkeypatch.setitem(copilot_native_status._sessions, session_id, session)
        monkeypatch.setitem(
            hook_watch._terminals, bridge_dir, hook_watch._Terminal(lambda: bool(running), end)
        )
        answer = await client.post(
            f"/v1/sessions/{session_id}/events",
            json={
                "type": "permission_mode_change",
                "labels": {LABEL: "copilot-native", MODE: "assisted", EXECUTION: "plan"},
            },
        )

    assert answer.status_code == (409 if busy else 200), answer.text
    assert bool(running) is busy
    # `omnigent copilot`, which showed the terminal, opens the same chat again.
    assert await hook_watch.continued_chat(session_id) == (None if busy else session_id)
