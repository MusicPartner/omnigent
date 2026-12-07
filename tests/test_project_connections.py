"""Project connections: validation, precedence, enforce and the project-required setting."""

from __future__ import annotations

import pytest

from omnigent.project_connections import (
    ProjectConnectionError,
    apply_connection_to_launch_args,
    connections_from_config,
    harness_family,
    parse_connection,
    require_project_if_configured,
    with_connection,
    without_connection,
)

CODEX = {"connections": {"codex": {"source": "harness-native", "codex_profile": "team-a"}}}
CLAUDE = {"connections": {"claude": {"claude_settings": "/home/u/team-a.json"}}}


def test_codex_profile_is_validated_and_defaults_to_enforce() -> None:
    connection = parse_connection("codex", {"codex_profile": "team-a.v2"})
    assert connection.codex_profile == "team-a.v2"
    assert connection.enforce is True
    assert connection.launch_args() == ["--profile", "team-a.v2"]


@pytest.mark.parametrize("profile", ["", "../x", "a b", "-p", None, 3])
def test_codex_profile_rejects_malformed_names(profile: object) -> None:
    with pytest.raises(ProjectConnectionError):
        parse_connection("codex", {"codex_profile": profile})


def test_claude_settings_is_a_path_not_inline_json() -> None:
    connection = parse_connection("claude", {"claude_settings": " C:\\cfg\\team.json "})
    assert connection.claude_settings == "C:\\cfg\\team.json"
    assert connection.launch_args() == ["--settings", "C:\\cfg\\team.json"]
    for bad in ('{"env": {"ANTHROPIC_API_KEY": "x"}}', "", "a\nb", None):
        with pytest.raises(ProjectConnectionError):
            parse_connection("claude", {"claude_settings": bad})


@pytest.mark.parametrize(
    ("family", "raw"),
    [
        ("gemini", {"codex_profile": "x"}),
        ("codex", {"codex_profile": "x", "api_key": "sk-secret"}),
        ("codex", {"codex_profile": "x", "source": "server-managed"}),
        ("codex", {"codex_profile": "x", "claude_settings": "/s.json"}),
        ("claude", {"claude_settings": "/s.json", "codex_profile": "x"}),
        ("codex", {"codex_profile": "x", "enforce": "yes"}),
        ("codex", "team-a"),
    ],
)
def test_parse_rejects_keys_other_sources_and_mismatched_fields(family: str, raw: object) -> None:
    with pytest.raises(ProjectConnectionError):
        parse_connection(family, raw)


def test_config_roundtrip_set_and_clear_keep_other_settings() -> None:
    config = {"agent_id": "a1"}
    config = with_connection(config, "codex", {"codex_profile": "team-a", "enforce": False})
    config = with_connection(config, "claude", {"claude_settings": "/s.json"})
    assert config["agent_id"] == "a1"
    parsed = connections_from_config(config)
    assert parsed["codex"].enforce is False
    assert parsed["claude"].claude_settings == "/s.json"

    config = without_connection(config, "codex")
    assert set(config["connections"]) == {"claude"}
    config = without_connection(config, "claude")
    assert config == {"agent_id": "a1"}
    assert without_connection(config, "claude") == {"agent_id": "a1"}


def test_connections_from_config_rejects_a_malformed_block() -> None:
    assert connections_from_config(None) == {}
    assert connections_from_config({}) == {}
    with pytest.raises(ProjectConnectionError):
        connections_from_config({"connections": ["codex"]})
    with pytest.raises(ProjectConnectionError):
        connections_from_config({"connections": {"codex": {"codex_profile": "bad name"}}})


def test_harness_family_covers_native_and_sdk_harnesses() -> None:
    assert harness_family("claude-native") == harness_family("claude-sdk") == "claude"
    assert harness_family("codex-native") == harness_family("codex") == "codex"
    assert harness_family("pi-native") is None
    assert harness_family(None) is None


def test_native_harness_gets_the_connection_launch_args() -> None:
    args = apply_connection_to_launch_args(
        project_config=CODEX,
        harness="codex-native",
        executor_auth=None,
        launch_args=["--model", "m"],
    )
    assert args == ["--model", "m", "--profile", "team-a"]
    args = apply_connection_to_launch_args(
        project_config=CLAUDE, harness="claude-native", executor_auth=None, launch_args=None
    )
    assert args == ["--settings", "/home/u/team-a.json"]


def test_agent_executor_auth_wins_over_the_project_connection() -> None:
    sentinel = object()
    args = apply_connection_to_launch_args(
        project_config=CODEX,
        harness="codex-native",
        executor_auth=sentinel,
        launch_args=["--model", "m"],
    )
    assert args == ["--model", "m"]
    # Even an SDK harness under enforce is left alone: the agent chose its credential.
    assert (
        apply_connection_to_launch_args(
            project_config=CODEX, harness="codex", executor_auth=sentinel, launch_args=None
        )
        is None
    )


def test_other_family_and_no_project_config_change_nothing() -> None:
    for harness in ("claude-native", "pi-native", None):
        assert apply_connection_to_launch_args(
            project_config=CODEX, harness=harness, executor_auth=None, launch_args=["-x"]
        ) == ["-x"]
    assert (
        apply_connection_to_launch_args(
            project_config=None, harness="codex-native", executor_auth=None, launch_args=None
        )
        is None
    )


def test_enforce_refuses_a_harness_that_cannot_apply_the_connection() -> None:
    with pytest.raises(ProjectConnectionError, match="codex harness yet"):
        apply_connection_to_launch_args(
            project_config=CODEX, harness="codex", executor_auth=None, launch_args=None
        )
    relaxed = with_connection(None, "codex", {"codex_profile": "team-a", "enforce": False})
    assert apply_connection_to_launch_args(
        project_config=relaxed, harness="codex", executor_auth=None, launch_args=["-x"]
    ) == ["-x"]


@pytest.mark.parametrize("existing", [["--profile", "mine"], ["-p", "mine"], ["--profile=mine"]])
def test_enforce_refuses_launch_args_that_pick_another_codex_profile(existing: list[str]) -> None:
    with pytest.raises(ProjectConnectionError, match="conflicts"):
        apply_connection_to_launch_args(
            project_config=CODEX, harness="codex-native", executor_auth=None, launch_args=existing
        )
    relaxed = with_connection(None, "codex", {"codex_profile": "team-a", "enforce": False})
    assert (
        apply_connection_to_launch_args(
            project_config=relaxed,
            harness="codex-native",
            executor_auth=None,
            launch_args=existing,
        )
        == existing
    )


def test_a_flag_after_the_prompt_separator_is_not_a_selection() -> None:
    args = apply_connection_to_launch_args(
        project_config=CODEX,
        harness="codex-native",
        executor_auth=None,
        launch_args=["--", "--profile", "text"],
    )
    assert args == ["--", "--profile", "text", "--profile", "team-a"]


def test_project_required_is_a_server_setting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OMNIGENT_PROJECT_REQUIRED", raising=False)
    require_project_if_configured(None, is_child=False)
    monkeypatch.setenv("OMNIGENT_PROJECT_REQUIRED", "true")
    with pytest.raises(ProjectConnectionError, match="requires a project"):
        require_project_if_configured(None, is_child=False)
    require_project_if_configured("p1", is_child=False)
    require_project_if_configured(None, is_child=True)
