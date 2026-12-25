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
    connections_enabled,
    connections_from_config,
    harness_family,
    host_configuration_ended,
    merge_claude_settings,
    parse_connection,
    project_required,
    project_required_from_config,
    require_applicable_connection,
    require_project_if_configured,
    routed_family,
    split_selector_args,
    with_connection,
    without_connection,
)
from omnigent.server.feature_flags import resolve_feature_flags

CID = "0123456789abcdef0123456789abcdef"
MANAGED = {"source": "managed", "connection_id": CID}
CODEX = {"connections": {"codex": MANAGED}}
#: What a project saved before a connection had to be managed.
HOST_BINDINGS = {
    "codex": {"source": "harness-native", "codex_profile": "team-a", "models": ["m"]},
    "claude": {"claude_settings": "/home/u/team-a.json", "isolate_config": False},
}
HOST_HARNESSES = [
    ("codex-native", "codex", "a Codex profile"),
    ("codex", "codex", "a Codex profile"),
    ("claude-native", "claude", "a Claude settings file"),
    ("claude-sdk", "claude", "a Claude settings file"),
]


@pytest.mark.parametrize("enforce", [True, False])
@pytest.mark.parametrize("family", HOST_BINDINGS)
def test_a_stored_host_binding_parses_but_cannot_be_saved(family: str, enforce: bool) -> None:
    raw = {**HOST_BINDINGS[family], "enforce": enforce}
    connection = connections_from_config({"connections": {family: raw}})[family]
    assert (connection.managed, connection.enforce) == (False, enforce)
    with pytest.raises(ProjectConnectionError, match=f"Bind a managed {family} connection"):
        with_connection({}, family, raw)


@pytest.mark.parametrize(("harness", "family", "names"), HOST_HARNESSES)
def test_an_enforced_host_binding_refuses_a_new_session_with_the_way_out(
    harness: str, family: str, names: str
) -> None:
    config = {"connections": HOST_BINDINGS}
    with pytest.raises(ProjectConnectionError) as refused:
        require_applicable_connection(
            project_config=config, harness=harness, executor_auth=None, launch_args=None
        )
    for part in (names, "the project enforces it", f"Bind a managed {family} connection"):
        assert part in str(refused.value)
    # The agent's own credential still wins.
    require_applicable_connection(
        project_config=config, harness=harness, executor_auth=object(), launch_args=None
    )


@pytest.mark.parametrize(("harness", "family", "names"), HOST_HARNESSES)
def test_an_optional_host_binding_leaves_the_session_unrouted(
    harness: str, family: str, names: str
) -> None:
    config = {"connections": {family: {**HOST_BINDINGS[family], "enforce": False}}}
    require_applicable_connection(
        project_config=config, harness=harness, executor_auth=None, launch_args=["--profile", "x"]
    )
    assert routed_family(project_config=config, harness=harness, executor_auth=None) is None


@pytest.mark.parametrize(
    ("family", "raw"),
    [
        ("gemini", MANAGED),
        ("codex", {**MANAGED, "api_key": "sk-secret"}),
        ("codex", {**MANAGED, "source": "server-managed"}),
        ("codex", {**MANAGED, "codex_profile": "x"}),
        ("claude", {**MANAGED, "claude_settings": "/s.json"}),
        ("codex", {**MANAGED, "enforce": "yes"}),
        ("codex", {"codex_profile": "x", "enforce": "yes"}),
        ("codex", "team-a"),
    ],
)
def test_parse_rejects_keys_other_sources_and_mixed_fields(family: str, raw: object) -> None:
    with pytest.raises(ProjectConnectionError):
        parse_connection(family, raw)


def test_config_roundtrip_set_and_clear_keep_other_settings() -> None:
    config = {"agent_id": "a1"}
    config = with_connection(config, "codex", {**MANAGED, "enforce": False})
    config = with_connection(config, "claude", MANAGED)
    assert config["agent_id"] == "a1"
    parsed = connections_from_config(config)
    assert parsed["codex"].enforce is False
    assert parsed["claude"].enforce is True and parsed["claude"].connection_id == CID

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
        connections_from_config({"connections": {"codex": {"source": "managed"}}})


def test_harness_family_covers_native_and_sdk_harnesses() -> None:
    assert harness_family("claude-native") == harness_family("claude-sdk") == "claude"
    assert harness_family("codex-native") == harness_family("codex") == "codex"
    assert harness_family("pi-native") is None
    assert harness_family(None) is None


def test_agent_executor_auth_wins_over_the_project_connection() -> None:
    sentinel = object()
    require_applicable_connection(
        project_config=CODEX,
        harness="codex-native",
        executor_auth=sentinel,
        launch_args=["--model", "m"],
    )
    # Even an SDK harness under enforce is left alone: the agent chose its credential.
    require_applicable_connection(
        project_config=CODEX, harness="codex", executor_auth=sentinel, launch_args=None
    )


def test_other_family_and_no_project_config_change_nothing() -> None:
    for harness in ("claude-native", "pi-native", None):
        require_applicable_connection(
            project_config=CODEX, harness=harness, executor_auth=None, launch_args=["-x"]
        )
    require_applicable_connection(
        project_config=None, harness="codex-native", executor_auth=None, launch_args=None
    )


@pytest.mark.parametrize("existing", [["--profile", "mine"], ["-p", "mine"], ["--profile=mine"]])
def test_enforce_refuses_launch_args_that_pick_another_codex_profile(existing: list[str]) -> None:
    with pytest.raises(ProjectConnectionError, match="conflicts"):
        require_applicable_connection(
            project_config=CODEX, harness="codex-native", executor_auth=None, launch_args=existing
        )
    relaxed = with_connection(None, "codex", {**MANAGED, "enforce": False})
    require_applicable_connection(
        project_config=relaxed,
        harness="codex-native",
        executor_auth=None,
        launch_args=existing,
    )


def test_a_flag_after_the_prompt_separator_is_not_a_selection() -> None:
    require_applicable_connection(
        project_config=CODEX,
        harness="codex-native",
        executor_auth=None,
        launch_args=["--", "--profile", "text"],
    )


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
    ("config", "harness", "auth", "expected"),
    [
        (CODEX, "codex-native", None, "codex"),
        (CODEX, "codex", None, "codex"),
        # The agent's own auth, another family and an unbound project are not routed.
        (CODEX, "codex-native", object(), None),
        (CODEX, "claude-native", None, None),
        (None, "codex-native", None, None),
    ],
)
def test_only_a_managed_connection_of_the_family_routes_a_session(
    config: dict | None, harness: str, auth: object, expected: str | None
) -> None:
    assert routed_family(project_config=config, harness=harness, executor_auth=auth) == expected


def test_ambient_credentials_are_stripped_per_family_only() -> None:
    assert "ANTHROPIC_API_KEY" in ambient_credentials_to_strip("claude")
    assert "OPENAI_API_KEY" in ambient_credentials_to_strip("codex")
    assert "ANTHROPIC_API_KEY" not in ambient_credentials_to_strip("codex")
    assert ambient_credentials_to_strip(None) == ()
    assert ambient_credentials_to_strip("other") == ()
    assert ambient_credentials_to_strip(["claude"]) == ()  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("family", "args", "remaining", "values"),
    [
        (
            "claude",
            ["--model", "opus", "--settings", "/a.json", "--settings=/b.json", "--", "--settings"],
            ["--model", "opus", "--", "--settings"],
            ["/a.json", "/b.json"],
        ),
        ("codex", ["-p", "a", "--profile=b", "--search"], ["--search"], ["a", "b"]),
        ("codex", ["--settings", "/a.json"], ["--settings", "/a.json"], []),
        # A flag without a value picks nothing.
        ("codex", ["--search", "--profile"], ["--search", "--profile"], []),
        ("copilot", ["--profile", "a"], ["--profile", "a"], []),
    ],
)
def test_split_selector_args_takes_only_the_familys_flags(
    family: str, args: list[str], remaining: list[str], values: list[str]
) -> None:
    assert split_selector_args(args, family) == (remaining, values)


@pytest.mark.parametrize("family", ["claude", "codex", "copilot"])
def test_every_family_says_why_an_old_session_cannot_start_again(family: str) -> None:
    text = host_configuration_ended(family)
    assert "the session cannot start again" in text
    assert f"Bind a managed {family} connection" in text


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
