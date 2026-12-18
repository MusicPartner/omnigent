"""Copilot ACP effort is scoped and applied before prompt on a live session."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from omnigent.inner.acp_executor import AcpAgentConfig, AcpExecutor
from omnigent.inner.executor import ExecutorConfig, TurnComplete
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


@pytest.mark.asyncio
@pytest.mark.parametrize("command", ["copilot --acp", "example --acp"])
async def test_effort_follows_warm_model_switch_and_resets(monkeypatch, command):
    executor = AcpExecutor(AcpAgentConfig(command=command, omnigent_mcp=False))
    monkeypatch.setattr(executor, "_proc", SimpleNamespace(returncode=None))
    monkeypatch.setattr(executor, "_ensure_initialized", AsyncMock())
    model, effort = "auto", "medium"
    calls = []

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
        return rows

    async def rpc(method, params, **_kwargs):
        nonlocal model, effort
        if method == "session/new":
            return {
                "result": {
                    "sessionId": "session",
                    "configOptions": options(),
                    "models": {"availableModels": [{"modelId": "example-model"}]},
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
            effort = value
        return {"result": {"configOptions": options()}}

    async def send(message):
        assert message["method"] == "session/prompt"
        assert message["params"]["sessionId"] == "session"
        calls.append(("prompt", effort))
        executor._pending.pop(message["id"]).set_result({"result": {}})

    monkeypatch.setattr(executor, "_rpc", rpc)
    monkeypatch.setattr(executor, "_send", send)
    for model_override, requested in [
        ("auto", "high"),
        ("example-model", "high"),
        ("example-model", "high"),
        ("example-model", None),
        ("example-model", "max"),
    ]:
        config = ExecutorConfig(model=model_override, extra={"reasoning_effort": requested})
        events = [
            event
            async for event in executor.run_turn(
                [{"role": "user", "content": "Hi"}], [], "", config
            )
        ]
        assert isinstance(events[-1], TurnComplete)

    if command.startswith("copilot"):
        assert calls == [
            ("prompt", "medium"),
            ("model", "example-model"),
            ("reasoning_effort", "high"),
            ("prompt", "high"),
            ("prompt", "high"),
            ("reasoning_effort", "medium"),
            ("prompt", "medium"),
            ("prompt", "medium"),
        ]
    else:
        assert (
            calls
            == [("prompt", "medium"), ("legacy_model", "example-model")]
            + [("prompt", "medium")] * 4
        )
