"""Project connections: validation, precedence, enforce and the project-required setting."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest
from fastapi import Request

from omnigent.project_connections import (
    ProjectConnectionError,
    ambient_credentials_to_strip,
    apply_connection_to_launch_args,
    connections_enabled,
    connections_from_config,
    harness_family,
    merge_claude_settings,
    parse_connection,
    project_required,
    project_required_from_config,
    require_project_if_configured,
    routed_family,
    split_settings_args,
    with_connection,
    without_connection,
)
from omnigent.server.feature_flags import resolve_feature_flags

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
    "path",
    ["/etc/team.json", "~/.claude/team.json", "~\\team.json", "C:\\cfg\\t.json", "d:/t.json"],
)
def test_claude_settings_accepts_plain_absolute_and_home_paths(path: str) -> None:
    assert parse_connection("claude", {"claude_settings": path}).claude_settings == path


@pytest.mark.parametrize(
    "path",
    [
        "team.json",
        "./team.json",
        "~",
        "/",
        "\\\\server\\share\\team.json",
        "//server/share/team.json",
        "\\\\.\\pipe\\name",
        "\\\\?\\C:\\team.json",
        "/dev/zero",
        "/proc/self/environ",
        "/sys",
        "C:\\cfg\\NUL",
        "C:\\cfg\\con.json",
        "~/COM1",
    ],
)
def test_claude_settings_refuses_relative_network_and_device_paths(path: str) -> None:
    with pytest.raises(ProjectConnectionError, match="network share or device"):
        parse_connection("claude", {"claude_settings": path})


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


def test_project_required_refuses_only_a_top_level_session_without_a_project() -> None:
    require_project_if_configured(None, is_child=False, required=False)
    with pytest.raises(ProjectConnectionError, match="requires a project"):
        require_project_if_configured(None, is_child=False, required=True)
    require_project_if_configured("p1", is_child=False, required=True)
    require_project_if_configured(None, is_child=True, required=True)


@pytest.mark.parametrize(
    ("config", "expected"),
    [({}, False), ({"project_required": False}, False), ({"project_required": True}, True)],
)
def test_project_required_config_key(config: dict[str, object], expected: bool) -> None:
    assert project_required_from_config(config) is expected


@pytest.mark.parametrize("value", ["true", 1, None])
def test_project_required_config_key_must_be_a_boolean(value: object) -> None:
    with pytest.raises(ValueError, match="project_required must be true or false"):
        project_required_from_config({"project_required": value})


def _request(features: str, *, required: bool) -> Request:
    app = SimpleNamespace(
        state=SimpleNamespace(
            feature_flags=resolve_feature_flags({"OMNIGENT_FEATURES": features}),
            project_required=required,
        )
    )
    return cast(Request, SimpleNamespace(app=app))


@pytest.mark.parametrize(
    ("features", "required", "connections", "needed"),
    [
        ("project_connections", True, True, True),
        ("project_connections", False, True, False),
        # The key applies only while the feature is on.
        ("", True, False, False),
        ("-project_connections", True, False, False),
    ],
)
def test_project_connections_gate_and_project_required(
    features: str, required: bool, connections: bool, needed: bool
) -> None:
    request = _request(features, required=required)
    assert connections_enabled(request) is connections
    assert project_required(request) is needed


def test_gate_is_off_for_an_app_without_feature_flags() -> None:
    request = cast(Request, SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace())))
    assert connections_enabled(request) is False
    assert project_required(request) is False


@pytest.mark.parametrize(
    ("config", "harness", "auth", "args", "expected"),
    [
        (CODEX, "codex-native", None, ["--profile", "team-a"], "codex"),
        (CODEX, "codex-native", None, ["--profile=team-a"], "codex"),
        (CLAUDE, "claude-native", None, ["--settings", "/home/u/team-a.json"], "claude"),
        # Another profile, no selector, the agent's own auth, a prompt after "--",
        # an SDK harness and an unbound project are not routed.
        (CODEX, "codex-native", None, ["--profile", "other"], None),
        (CODEX, "codex-native", None, [], None),
        (CODEX, "codex-native", object(), ["--profile", "team-a"], None),
        (CODEX, "codex-native", None, ["--", "--profile", "team-a"], None),
        (CODEX, "codex", None, ["--profile", "team-a"], None),
        (None, "codex-native", None, ["--profile", "team-a"], None),
    ],
)
def test_routed_family_needs_the_connection_selector_in_the_launch_args(
    config: dict | None, harness: str, auth: object, args: list[str], expected: str | None
) -> None:
    assert (
        routed_family(project_config=config, harness=harness, executor_auth=auth, launch_args=args)
        == expected
    )


def test_ambient_credentials_are_stripped_per_family_only() -> None:
    assert "ANTHROPIC_API_KEY" in ambient_credentials_to_strip("claude")
    assert "OPENAI_API_KEY" in ambient_credentials_to_strip("codex")
    assert "ANTHROPIC_API_KEY" not in ambient_credentials_to_strip("codex")
    assert ambient_credentials_to_strip(None) == ()
    assert ambient_credentials_to_strip("other") == ()
    assert ambient_credentials_to_strip(["claude"]) == ()  # type: ignore[arg-type]


def test_split_settings_args_takes_every_settings_value() -> None:
    remaining, values = split_settings_args(
        [
            "--model",
            "opus",
            "--settings",
            "/p/a.json",
            "--settings=/p/b.json",
            "--",
            "--settings",
            "x",
        ]
    )
    assert remaining == ["--model", "opus", "--", "--settings", "x"]
    assert values == ["/p/a.json", "/p/b.json"]


def test_project_settings_merge_keeps_omnigent_hooks_and_permissions(tmp_path: Path) -> None:
    project = tmp_path / "project.json"
    project.write_text(
        json.dumps(
            {
                "env": {"ANTHROPIC_BASE_URL": "https://gateway.example.test"},
                "model": "project-model",
                "hooks": {"Stop": [{"hooks": [{"type": "command", "command": "project"}]}]},
                "permissions": {"allow": ["Read"], "defaultMode": "default"},
            }
        ),
        encoding="utf-8",
    )
    ours = {
        "model": "launch-model",
        "hooks": {
            "Stop": [{"hooks": [{"type": "command", "command": "omnigent"}]}],
            "SessionEnd": [],
        },
        "permissions": {"defaultMode": "plan"},
    }
    merged = merge_claude_settings(ours, [str(project)])
    assert merged["env"] == {"ANTHROPIC_BASE_URL": "https://gateway.example.test"}
    assert merged["model"] == "launch-model"
    stop = [entry["hooks"][0]["command"] for entry in merged["hooks"]["Stop"]]
    assert stop == ["project", "omnigent"]
    assert "SessionEnd" in merged["hooks"]
    assert merged["permissions"] == {"allow": ["Read"], "defaultMode": "plan"}


def test_project_model_applies_when_omnigent_sets_none(tmp_path: Path) -> None:
    merged = merge_claude_settings({"hooks": {}}, ['{"model": "project-model"}'])
    assert merged["model"] == "project-model"


@pytest.mark.parametrize("content", ["{not json", "[1]"])
def test_unreadable_project_settings_refuse_the_launch(tmp_path: Path, content: str) -> None:
    broken = tmp_path / "broken.json"
    broken.write_text(content, encoding="utf-8")
    with pytest.raises(ProjectConnectionError, match="settings"):
        merge_claude_settings({}, [str(broken)])
    with pytest.raises(ProjectConnectionError, match="cannot be read"):
        merge_claude_settings({}, [str(tmp_path / "missing.json")])
