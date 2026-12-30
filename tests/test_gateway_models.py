"""Which harness a gateway model suits, and which configured model each harness runs."""

from __future__ import annotations

import pytest

from omnigent.gateway_models import (
    default_model_for,
    is_cheap_tier,
    match_offered_model,
    model_families,
    models_for_family,
    offered_claude_name,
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


_CLAUDE_OFFERED = [
    {"id": "anthropic:claude-haiku-5-5", "anthropic_id": "claude-haiku-5-5", "default": True},
    {"id": "anthropic:claude-opus-4-1", "anthropic_id": "claude-opus-4-1"},
    {"id": "anthropic:claude-opus-5-5", "anthropic_id": "claude-opus-5-5"},
    {"id": "anthropic:claude-sonnet-5-5", "anthropic_id": "claude-sonnet-5-5"},
]


@pytest.mark.parametrize(
    ("requested", "expected"),
    [
        ("anthropic:claude-opus-5-5", "anthropic:claude-opus-5-5"),  # stored id
        ("claude-opus-5-5", "anthropic:claude-opus-5-5"),  # bare name
        ("github-copilot:claude-sonnet-5-5", "anthropic:claude-sonnet-5-5"),  # other prefix
        ("opus", "anthropic:claude-opus-5-5"),  # alias: newest of the family
        ("opus[1m]", "anthropic:claude-opus-5-5"),  # Claude Code's context suffix
        ("Sonnet", "anthropic:claude-sonnet-5-5"),
        ("haiku", "anthropic:claude-haiku-5-5"),
        ("fable", None),  # the connection offers no Fable
        ("gpt-6-luna", None),
        ("", None),
        (None, None),
    ],
)
def test_match_offered_model_finds_the_entry_a_session_names(
    requested: str | None, expected: str | None
) -> None:
    picked = match_offered_model(_CLAUDE_OFFERED, requested)
    assert (picked["id"] if picked else None) == expected


_CLAUDE_MARKED = [
    *_CLAUDE_OFFERED,
    {"id": "anthropic:claude-opus-4-1[1m]", "anthropic_id": "claude-opus-4-1[1m]"},
]


@pytest.mark.parametrize(
    ("offered", "requested", "expected"),
    [
        (_CLAUDE_OFFERED, "opus[1m]", "claude-opus-5-5[1m]"),
        (_CLAUDE_OFFERED, "claude-opus-5-5[1m]", "claude-opus-5-5[1m]"),
        (_CLAUDE_OFFERED, "anthropic:claude-opus-5-5[1m]", "claude-opus-5-5[1m]"),
        (_CLAUDE_OFFERED, "opus", "claude-opus-5-5"),
        (_CLAUDE_OFFERED, "fable[1m]", None),
        (_CLAUDE_OFFERED, None, None),
        # An entry listed with the marker wins, and gets no second one.
        (_CLAUDE_MARKED, "opus[1m]", "claude-opus-4-1[1m]"),
        (_CLAUDE_MARKED, "claude-opus-4-1[1M]", "claude-opus-4-1[1m]"),
        (_CLAUDE_MARKED, "claude-opus-5-5[1m]", "claude-opus-5-5[1m]"),
        (_CLAUDE_MARKED, "claude-opus-4-1", "claude-opus-4-1"),
        ([{"id": "team/claude-opus-5-5"}], "opus[1m]", "team/claude-opus-5-5[1m]"),
    ],
)
def test_a_claude_name_keeps_the_context_marker_a_session_asks_for(
    offered: list[dict[str, object]], requested: str | None, expected: str | None
) -> None:
    assert offered_claude_name(offered, requested) == expected


def test_a_claude_alias_prefers_the_family_default_over_the_newest() -> None:
    offered = [
        {"id": "claude-opus-4-1", "default": True},
        {"id": "claude-opus-5-5"},
    ]
    assert match_offered_model(offered, "opus") == {"id": "claude-opus-4-1", "default": True}


def test_a_claude_alias_takes_the_larger_window_only_when_asked() -> None:
    marked, plain = {"id": "claude-opus-5-5[1m]"}, {"id": "claude-opus-5-5"}
    for offered in ([marked, plain], [plain, marked]):
        assert match_offered_model(offered, "opus") == plain
        assert offered_claude_name(offered, "opus[1m]") == "claude-opus-5-5[1m]"


def test_a_model_of_two_providers_is_the_defaults_in_any_order() -> None:
    """The session page lists the default first, the runner keeps the connection's order."""
    other, default = {"id": "azure:gpt-6-luna"}, {"id": "openai:gpt-6-luna", "default": True}
    for offered in ([other, default], [default, other]):
        assert match_offered_model(offered, "gpt-6-luna") == default
        assert match_offered_model(offered, "azure:gpt-6-luna") == other


def test_a_bare_codex_name_matches_its_prefixed_entry() -> None:
    offered = [{"id": "openai:gpt-6-luna"}, {"id": "openai:gpt-6-astra"}]
    assert match_offered_model(offered, "gpt-6-astra") == {"id": "openai:gpt-6-astra"}


def test_route_prefixes_and_dotted_versions_match_like_a_deployed_connection() -> None:
    # The shapes a real connection lists: a route prefix and a dotted version.
    offered = [
        {"id": "team/claude-haiku-5-5"},
        {"id": "team/claude-opus-5-5"},
        {"id": "github-copilot:claude-sonnet-5.5"},
    ]
    assert match_offered_model(offered, "claude-opus-5-5") == {"id": "team/claude-opus-5-5"}
    assert match_offered_model(offered, "opus") == {"id": "team/claude-opus-5-5"}
    sonnet = {"id": "github-copilot:claude-sonnet-5.5"}
    assert match_offered_model(offered, "claude-sonnet-5-5") == sonnet
    assert match_offered_model(offered, "sonnet") == sonnet
