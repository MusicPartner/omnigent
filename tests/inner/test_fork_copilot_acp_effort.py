"""Copilot ACP effort is scoped and applied before prompt on a live session.

Covers ``omnigent._fork.copilot_acp_effort``.
"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from omnigent.inner import acp_models
from omnigent.inner.acp_executor import AcpAgentConfig, AcpExecutor
from omnigent.inner.executor import (
    ExecutorConfig,
    ExecutorError,
    ModelOptionsReported,
    TurnComplete,
)
from omnigent.server.routes import harnesses
from omnigent.server.routes._sessions import helpers, orchestration
from omnigent.util.reasoning_effort import validate_effort_for_harness


def test_copilot_catalog_and_validation_are_scoped(monkeypatch):
    monkeypatch.setattr(harnesses, "require_user", lambda *_: None)
    monkeypatch.setattr(harnesses, "harness_catalog", list)
    monkeypatch.setattr(harnesses, "harness_setup_steps_by_spelling", dict)
    app = FastAPI()
    app.include_router(harnesses.create_harnesses_router())
    with TestClient(app) as client:
        response = client.get("/harnesses")
    assert response.status_code == 200
    assert response.json()["effort_families"] == {
        "acp:copilot-cli": "copilot-acp",
        "copilot-native": "copilot-acp",
    }
    assert response.json()["data"] == []
    assert validate_effort_for_harness("max", "acp:copilot-cli") == "max"
    with pytest.raises(ValueError, match="does not support"):
        validate_effort_for_harness("max", "acp:example")


@pytest.mark.parametrize(
    ("command", "efforts"),
    [("copilot --acp", {"model-a": ["low", "high"]}), ("example --acp", {})],
)
def test_launch_picker_lists_the_active_models_efforts(command, efforts):
    executor = acp_models._probe_executor_class()(
        AcpAgentConfig(command=command, omnigent_mcp=False)
    )
    executor._note_config_options(
        [
            {
                "id": "model",
                "type": "select",
                "currentValue": "model-a",
                "options": [{"value": "model-a"}, {"value": "model-b"}],
            },
            {
                "id": "reasoning_effort",
                "type": "select",
                "currentValue": "low",
                "options": [{"value": "low"}, {"value": "high"}],
            },
        ]
    )
    rows = acp_models._advertised_rows(executor)
    assert [row["id"] for row in rows] == ["model-a", "model-b"]
    assert {
        row["id"]: [level["reasoningEffort"] for level in row["supportedReasoningEfforts"]]
        for row in rows
        if "supportedReasoningEfforts" in row
    } == efforts


@pytest.mark.asyncio
@pytest.mark.parametrize("command", ["copilot --acp", "example --acp"])
async def test_effort_follows_warm_model_switch_and_resets(monkeypatch, command):
    executor = AcpExecutor(AcpAgentConfig(command=command, omnigent_mcp=False))
    monkeypatch.setattr(executor, "_proc", SimpleNamespace(returncode=None))
    monkeypatch.setattr(executor, "_ensure_initialized", AsyncMock())
    model, effort = "auto", "medium"
    calls = []
    reject_effort = True

    def options():
        rows = [{"id": "model", "type": "select", "currentValue": model}]
        if model == "example-model":
            rows.append(
                {
                    "id": "reasoning_effort",
                    "type": "select",
                    "currentValue": effort,
                    "options": [{"value": level} for level in ("medium", "high")],
                }
            )
        elif model == "other-model":
            rows.append(
                {
                    "id": "reasoning_effort",
                    "type": "select",
                    "currentValue": "low",
                    "options": [{"options": [{"value": "low"}]}],
                }
            )
        return rows

    async def rpc(method, params, **_kwargs):
        nonlocal model, effort, reject_effort
        if method == "session/new":
            return {
                "result": {
                    "sessionId": "session",
                    "configOptions": options(),
                    "models": {
                        "availableModels": [
                            {"modelId": model_id}
                            for model_id in ("auto", "example-model", "other-model")
                        ]
                    },
                }
            }
        assert params["sessionId"] == "session"
        if method == "session/set_model":
            calls.append(("legacy_model", params["modelId"]))
            model = params["modelId"]
            return {"result": {}}
        assert method == "session/set_config_option"
        option, value = params["configId"], params["value"]
        calls.append((option, value))
        if option == "model":
            model = value
        else:
            assert option == "reasoning_effort"
            if not reject_effort:
                effort = value
            reject_effort = False
        return {"result": {"configOptions": options()}}

    async def send(message):
        assert message["method"] == "session/prompt"
        assert message["params"]["sessionId"] == "session"
        calls.append(("prompt", effort))
        executor._pending.pop(message["id"]).set_result({"result": {}})

    monkeypatch.setattr(executor, "_rpc", rpc)
    monkeypatch.setattr(executor, "_send", send)
    is_copilot = command.startswith("copilot")
    for model_override, requested, error, levels in [
        # A model without levels keeps its own effort, also after a switch from one with levels.
        ("auto", "high", None, []),
        ("example-model", "high", "Copilot reported 'medium'", []),
        ("example-model", "high", None, ["medium", "high"]),
        ("example-model", "high", None, ["medium", "high"]),
        ("example-model", "max", "Available levels: medium, high", []),
        ("example-model", None, None, ["medium", "high"]),
        ("other-model", None, None, ["low"]),
        ("auto", None, None, []),
        ("auto", "high", None, []),
    ]:
        config = ExecutorConfig(model=model_override, extra={"reasoning_effort": requested})
        events = [
            event
            async for event in executor.run_turn(
                [{"role": "user", "content": "Hi"}], [], "", config
            )
        ]
        if is_copilot and error is not None:
            assert isinstance(events[-1], ExecutorError)
            assert events[-1].retryable
            assert events[-1].preserve_session
            assert error in events[-1].message
        else:
            assert isinstance(events[-1], TurnComplete)
            report = next(event for event in events if isinstance(event, ModelOptionsReported))
            assert {
                row["id"]: row["supportedReasoningEfforts"]
                for row in report.models
                if "supportedReasoningEfforts" in row
            } == (
                {model_override: [{"reasoningEffort": level} for level in levels]}
                if is_copilot
                else {}
            )

    if is_copilot:
        assert calls == [
            ("prompt", "medium"),
            ("model", "example-model"),
            ("reasoning_effort", "high"),
            ("reasoning_effort", "high"),
            ("prompt", "high"),
            ("prompt", "high"),
            ("reasoning_effort", "medium"),
            ("prompt", "medium"),
            ("model", "other-model"),
            ("prompt", "medium"),
            ("model", "auto"),
            *[("prompt", "medium")] * 2,
        ]
    else:
        assert calls == [
            ("prompt", "medium"),
            ("legacy_model", "example-model"),
            *[("prompt", "medium")] * 5,
            ("legacy_model", "other-model"),
            ("prompt", "medium"),
            ("legacy_model", "auto"),
            *[("prompt", "medium")] * 2,
        ]


@pytest.mark.asyncio
@pytest.mark.parametrize("curated", [False, True])
async def test_live_effort_updates_keep_the_picker_model_scope(monkeypatch, curated):
    from omnigent.server.schemas import NativeModelOption

    session_id = "session"
    pushed = {}
    rows = [
        {"id": model, "displayName": model, "isDefault": False} for model in ("first", "second")
    ]
    curated_rows = rows[:1] if curated else []
    monkeypatch.setattr(helpers, "_pushed_model_options_cache", pushed)
    monkeypatch.setattr(orchestration, "_pushed_model_options_cache", pushed)
    monkeypatch.setattr(orchestration, "_model_options_cache", {session_id: curated_rows})
    monkeypatch.setattr(helpers, "_resolve_harness", lambda _: "acp:copilot-cli")
    published = MagicMock()
    monkeypatch.setattr(helpers, "_publish_model_options", published)
    conv = SimpleNamespace(labels={})

    helpers._persist_external_model_options(
        session_id, conv, SimpleNamespace(data={"models": rows})
    )
    for index, value in enumerate(("high", "low")):
        reported = [dict(row) for row in rows]
        reported[index]["supportedReasoningEfforts"] = [{"reasoningEffort": value}]
        helpers._persist_external_model_options(
            session_id, conv, SimpleNamespace(data={"models": reported})
        )
        options = await orchestration._fetch_model_options(
            None, session_id, conv, harness="acp:copilot-cli"
        )
        assert [row["id"] for row in options] == [row["id"] for row in (curated_rows or rows)]
        assert {
            row.id: [option.reasoningEffort for option in row.supportedReasoningEfforts]
            for row in map(NativeModelOption.model_validate, options)
            if row.supportedReasoningEfforts
        } == ({rows[index]["id"]: [value]} if not curated or index == 0 else {})
    assert published.call_count == 3


@pytest.mark.parametrize(
    ("harness", "session"),
    [("acp:copilot-cli--review", "acp:copilot-cli"), ("acp:other", "acp")],
)
def test_a_copilot_entry_with_other_arguments_is_a_copilot_session(
    harness: str, session: str
) -> None:
    from omnigent._fork.copilot_acp_effort import session_harness_name
    from omnigent.util.reasoning_effort import efforts_for_harness

    assert session_harness_name(harness) == session
    copilot = efforts_for_harness("acp:copilot-cli")
    assert (efforts_for_harness(harness) == copilot) is (session == "acp:copilot-cli")


_EFFORT_OPTIONS = [
    {
        "id": "reasoning_effort",
        "type": "select",
        "currentValue": "low",
        "options": [{"value": "low"}, {"value": "high"}],
    }
]


def _on_a_connection(monkeypatch: pytest.MonkeyPatch) -> None:
    from omnigent.inner.copilot_provider import copilot_route, provider_handoff_env

    route = copilot_route("https://gateway.example.com/v1", "key", ({"id": "model-a"},))
    for name, value in provider_handoff_env(route).items():
        monkeypatch.setenv(name, value)


def _executor(command: str = "copilot --acp") -> AcpExecutor:
    executor = AcpExecutor(AcpAgentConfig(command=command, omnigent_mcp=False))
    executor._advertised_models = [("model-a", "Model A")]
    executor._active_model = "model-a"
    executor._note_config_options(_EFFORT_OPTIONS)
    return executor


@pytest.mark.parametrize("routed", [False, True])
def test_a_connection_offers_no_effort(monkeypatch: pytest.MonkeyPatch, routed: bool) -> None:
    if routed:
        _on_a_connection(monkeypatch)
    [row] = _executor()._model_options()
    levels = [level["reasoningEffort"] for level in row["supportedReasoningEfforts"]]
    assert levels == ([] if routed else ["low", "high"])


@pytest.mark.asyncio
async def test_a_stored_effort_stops_no_turn_on_a_connection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _on_a_connection(monkeypatch)
    executor = _executor()
    rpc = AsyncMock()
    monkeypatch.setattr(executor, "_rpc", rpc)

    configure = executor._turn_options(ExecutorConfig(extra={"reasoning_effort": "high"}))
    assert await configure("session") is None
    rpc.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("harness", "family", "turn", "told"),
    [
        ("acp", "copilot", {"reasoning": {"effort": "high"}}, True),
        ("acp", "copilot", {}, False),
        ("acp", None, {"reasoning": {"effort": "high"}}, False),
        ("copilot", "copilot", {"reasoning": {"effort": "high"}}, False),
    ],
)
async def test_the_person_is_told_after_the_turn(
    monkeypatch: pytest.MonkeyPatch, harness: str, family: str | None, turn: dict, told: bool
) -> None:
    from omnigent._fork import copilot_acp_effort, launch_notes
    from omnigent.model_routes import PreparedRoute

    order: list[str] = []
    notes: list[tuple] = []

    async def post(client: object, session_id: str, *, code: str, note: str) -> None:
        order.append("note")
        notes.append((client, session_id, code, "effort" in note))

    monkeypatch.setattr(launch_notes, "post_note", post)
    route = PreparedRoute("test", family) if family else None
    state = SimpleNamespace(route=route)
    ready = copilot_acp_effort._tell_about_effort(AsyncMock(return_value=state), None)

    async def run_turn() -> None:
        assert await ready("session", harness, "client", turn) is state
        await asyncio.sleep(0)
        order.append("turn ended")

    # Each turn sends it: the server keeps the first, and a lost one is sent again.
    for _ in range(2):
        await asyncio.create_task(run_turn())
        for _ in range(3):
            await asyncio.sleep(0)

    expected = [("client", "session", "copilot_acp_effort_not_used", True)] * 2
    assert notes == (expected if told else [])
    assert order[0] == "turn ended"


def test_the_runner_asks_at_every_turn() -> None:
    from omnigent.runner import app

    assert app.session_route_ready.__wrapped__ is not None
