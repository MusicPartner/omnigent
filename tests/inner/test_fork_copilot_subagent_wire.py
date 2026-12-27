"""A Copilot SDK sub-agent on a connection model with another API is called over it (W-754)."""

from __future__ import annotations

import sys
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest

from omnigent._fork import copilot_routes
from omnigent.inner.copilot_provider import copilot_route
from omnigent.inner.copilot_sdk_session import _with_byok_provider

BASE_URL = "https://gateway.example.com/v1"
MIXED = (
    {"id": "chat-a", "wire_api": "chat", "default": True, "context_window": 9000},
    {"id": "resp-b", "wire_api": "responses", "vision": True, "context_window": 5000},
    {"id": "chat-c", "wire_api": "chat"},
)


@pytest.fixture(autouse=True)
def _sdk(monkeypatch: pytest.MonkeyPatch) -> None:
    """The one SDK name a model with vision needs."""
    module = ModuleType("copilot")
    module.ModelCapabilitiesOverride = SimpleNamespace(from_dict=dict)  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "copilot", module)


def _inference(models: tuple[dict[str, Any], ...], model: str) -> dict[str, Any]:
    route = copilot_route(BASE_URL, "sk-fixture-1234567890", models)
    config = copilot_routes.sdk_provider_config(route, model)
    config["other_models"] = copilot_routes.sdk_other_models(route, model)
    options = _with_byok_provider({"inference": {}}, config, model)
    assert options["model"] == f"omnigent/{model}"
    return options["inference"]


@pytest.mark.parametrize(
    ("model", "selectable"),
    [
        ("chat-a", {"omnigent/chat-a", "omnigent-responses/resp-b", "omnigent/chat-c"}),
        (
            "resp-b",
            {"omnigent/resp-b", "omnigent-completions/chat-a", "omnigent-completions/chat-c"},
        ),
    ],
)
def test_the_session_names_a_provider_for_the_other_api(model: str, selectable: set[str]) -> None:
    inference = _inference(MIXED, model)

    wires = {provider["name"]: provider["wire_api"] for provider in inference["providers"]}
    assert {f"{m['provider']}/{m['id']}": wires[m["provider"]] for m in inference["models"]} == {
        name: "responses" if name.endswith("resp-b") else "completions" for name in selectable
    }
    # A bare name goes to the session's own provider, as before.
    assert inference["default_provider"] == "omnigent"
    for provider in inference["providers"]:
        assert provider["base_url"] == BASE_URL
        assert not {"other_models", "id", "vision", "max_prompt_tokens"} & set(provider)
    entries = {entry["id"]: entry for entry in inference["models"]}
    assert entries["chat-a"]["max_prompt_tokens"] == 9000
    assert entries["resp-b"]["capabilities"] == {"supports": {"vision": True}}


def test_a_connection_with_one_api_registers_the_sessions_model_only() -> None:
    inference = _inference(({"id": "chat-a", "default": True}, {"id": "chat-c"}), "chat-a")

    assert [provider["name"] for provider in inference["providers"]] == ["omnigent"]
    assert [model["id"] for model in inference["models"]] == ["chat-a"]
