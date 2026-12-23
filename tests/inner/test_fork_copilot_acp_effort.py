"""Copilot ACP effort is scoped and applied before prompt on a live session."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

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
    assert response.json()["effort_families"] == {"acp:copilot-cli": "copilot-acp"}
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
        ("auto", "high", "Available levels: none (no selectable effort levels)", []),
        ("example-model", "high", "Copilot reported 'medium'", []),
        ("example-model", "high", None, ["medium", "high"]),
        ("example-model", "high", None, ["medium", "high"]),
        ("example-model", "max", "Available levels: medium, high", []),
        ("example-model", None, None, ["medium", "high"]),
        ("other-model", None, None, ["low"]),
        ("auto", None, None, []),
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
            ("prompt", "medium"),
        ]
    else:
        assert calls == [
            ("prompt", "medium"),
            ("legacy_model", "example-model"),
            *[("prompt", "medium")] * 5,
            ("legacy_model", "other-model"),
            ("prompt", "medium"),
            ("legacy_model", "auto"),
            ("prompt", "medium"),
        ]
