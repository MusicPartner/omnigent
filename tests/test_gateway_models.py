"""Which harness a gateway model suits, and which configured model each harness runs."""

from __future__ import annotations

import pytest

from omnigent.gateway_models import (
    default_model_for,
    is_cheap_tier,
    model_families,
    models_for_family,
    suited_harnesses,
    vendor_family,
    wire_api_for,
)


@pytest.mark.parametrize(
    ("model_id", "vendor"),
    [
        ("gpt-6-luna", "openai"),
        ("openai:gpt-6-luna", "openai"),
        ("azure/gpt-6-astra", "openai"),
        ("o4", "openai"),
        ("o4-mini", "openai"),
        ("codex-mini-latest", "openai"),
        ("chatgpt-5", "openai"),
        ("github-copilot:claude-opus-5.5", "anthropic"),
        ("Claude-Haiku-5", "anthropic"),
        ("vertex/gemini-4-argon", "google"),
        ("team/coder", "other"),
        ("omni-model", "other"),
    ],
)
def test_vendor_family_reads_the_name_after_the_last_prefix(model_id: str, vendor: str) -> None:
    assert vendor_family(model_id) == vendor


def test_a_single_declared_api_wins_and_both_leave_it_to_the_family() -> None:
    assert wire_api_for("anthropic", endpoints=["/v1/responses"]) == "responses"
    assert wire_api_for("openai", endpoints=["/chat/completions"]) == "chat"
    both = ["/chat/completions", "/responses"]
    assert wire_api_for("openai", endpoints=both) == "responses"
    assert wire_api_for("google", endpoints=both) == "chat"
    assert wire_api_for("other", endpoints=both) == "chat"


def test_litellm_mode_responses_restricts_but_mode_chat_does_not() -> None:
    assert wire_api_for("anthropic", mode="responses") == "responses"
    # Azure GPT aliases report mode "chat" yet are served over Responses.
    assert wire_api_for("openai", mode="chat") == "responses"


def test_nothing_declared_uses_the_family_and_unknown_stays_unknown() -> None:
    assert wire_api_for("openai") == "responses"
    assert wire_api_for("anthropic") == "chat"
    assert wire_api_for("google") == "chat"
    assert wire_api_for("other") is None


def test_suited_harnesses_follow_vendor_and_api() -> None:
    assert suited_harnesses("openai", "responses") == ("codex", "copilot")
    assert suited_harnesses("anthropic", "chat") == ("claude", "copilot")
    assert suited_harnesses("google", "chat") == ("copilot",)
    assert suited_harnesses("other", None) == ()


@pytest.mark.parametrize(
    ("model_id", "cheap"),
    [
        ("claude-haiku-5", True),
        ("openai:gpt-6-mini", True),
        ("gpt-6-luna", True),
        ("gemini-4-flash", False),
        ("claude-opus-5", False),
    ],
)
def test_cheap_tier_matches_whole_name_tokens(model_id: str, cheap: bool) -> None:
    assert is_cheap_tier(model_id) is cheap


def test_entries_without_harnesses_are_offered_by_vendor_family() -> None:
    assert model_families({"id": "claude-haiku-5"}) == ("claude", "copilot")
    assert model_families({"id": "gpt-6-luna"}) == ("codex", "copilot")
    assert model_families({"id": "team-alias"}) == ("claude", "codex", "copilot")
    assert model_families({"id": "claude-haiku-5", "harnesses": ["copilot"]}) == ("copilot",)


def test_each_family_gets_its_own_default() -> None:
    models = [
        {"id": "claude-sonnet-5"},
        {"id": "claude-haiku-5", "default": True},
        {"id": "gpt-6-luna"},
    ]
    assert [m["id"] for m in models_for_family(models, "codex")] == ["gpt-6-luna"]
    assert default_model_for(models, "claude") == {"id": "claude-haiku-5", "default": True}
    # No marked default for Codex: its first model.
    assert default_model_for(models, "codex") == {"id": "gpt-6-luna"}
    assert default_model_for([{"id": "claude-haiku-5"}], "codex") is None
