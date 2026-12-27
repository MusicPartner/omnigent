"""Copilot as a project connection family: managed connections only, as a BYOK provider."""

from __future__ import annotations

import contextlib
import logging
from types import SimpleNamespace

import pytest

from omnigent._fork.copilot_routes import acp_spawn_contribution, native_launch_contribution
from omnigent.errors import OmnigentError
from omnigent.harness_aliases import canonicalize_harness
from omnigent.inner.copilot_provider import (
    CopilotProviderError,
    copilot_route,
    provider_handoff_env,
)
from omnigent.managed_connections import ManagedConnectionError, _validate_harnesses
from omnigent.project_connection_models import managed_model_ids, project_model_options
from omnigent.project_connections import (
    MANAGED_CONNECTION_LABEL_KEY,
    PROJECT_CONNECTION_LABEL_KEY,
    ProjectConnectionError,
    apply_project_connection_at_create,
    harness_family,
    namespaced_harness,
    parse_connection,
    require_applicable_connection,
    routed_family,
    routing_label,
    split_routing_label,
    with_connection,
)
from omnigent.runtime.launch_contributions import LaunchRequest, LaunchStage

CID = "0123456789abcdef0123456789abcdef"
MANAGED = {"source": "managed", "connection_id": CID}
CONFIG = {"connections": {"copilot": MANAGED}}


@pytest.mark.parametrize(
    ("harness", "agent"), [("copilot-native", "GitHub Copilot"), ("acp", "Copilot ACP")]
)
def test_a_connection_without_models_starts_no_agent_without_a_pick(
    harness: str, agent: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    handoff = provider_handoff_env(copilot_route("https://gateway.example.com/v1", "sk-x", ()))
    for name, value in handoff.items():
        monkeypatch.setenv(name, value)

    def start(*args: str) -> None:
        if harness == "acp":
            executor = SimpleNamespace(
                _config=SimpleNamespace(command="copilot --acp"),
                _argv=["copilot", "--acp", *args],
            )
            acp_spawn_contribution(
                LaunchRequest(
                    LaunchStage.AGENT_PROCESS, "acp", "acp", None, handoff, executor=executor
                )
            )
        else:
            native_launch_contribution(
                LaunchRequest(
                    LaunchStage.NATIVE_SESSION, harness, harness, None, handoff, args=args
                )
            )

    with pytest.raises((CopilotProviderError, OmnigentError)) as refused:
        start()
    assert str(refused.value).startswith(f"{agent} was not started:")
    assert "offers no models and none was picked" in str(refused.value)
    assert "Settings > Model connections" in str(refused.value)
    # A picked model starts.
    start("--model", "team-gpt")


@pytest.mark.parametrize(
    ("harness", "family"),
    [("copilot", "copilot"), ("acp:copilot-cli", "copilot"), ("acp:other", None), ("acp", None)],
)
def test_copilot_harnesses_belong_to_the_copilot_family(harness: str, family: str | None) -> None:
    assert harness_family(harness) == family


def test_a_copilot_connection_binds_a_managed_connection() -> None:
    connection = parse_connection("copilot", MANAGED)
    assert connection.family == "copilot"
    assert connection.connection_id == CID
    assert with_connection({}, "copilot", MANAGED)["connections"]["copilot"]["source"] == "managed"


@pytest.mark.parametrize(
    "raw",
    [
        {},
        {"source": "harness-native"},
        {"codex_profile": "team-a"},
        {"claude_settings": "/s.json"},
    ],
)
def test_a_copilot_connection_without_a_managed_source_is_refused(raw: dict[str, str]) -> None:
    with pytest.raises(ProjectConnectionError, match="must be a managed connection"):
        parse_connection("copilot", raw)


def test_an_unknown_family_lists_copilot() -> None:
    with pytest.raises(ProjectConnectionError, match="claude, codex or copilot"):
        parse_connection("gemini", MANAGED)


def test_a_managed_connection_may_allow_copilot() -> None:
    assert _validate_harnesses(["copilot"]) == ("copilot",)
    assert "copilot" in _validate_harnesses(None)
    with pytest.raises(ManagedConnectionError):
        _validate_harnesses(["copilot-cli"])


@pytest.mark.parametrize("harness", ["copilot", "acp:copilot-cli"])
def test_a_copilot_session_is_routed_through_the_managed_connection(harness: str) -> None:
    # Enforced and applicable: no refusal, no launch flag, and the session is labelled.
    require_applicable_connection(
        project_config=CONFIG, harness=harness, executor_auth=None, launch_args=None
    )
    family = routed_family(project_config=CONFIG, harness=harness, executor_auth=None)
    assert family == "copilot"
    assert split_routing_label(routing_label(family)) == ("copilot", True)


def test_an_explicit_agent_auth_wins_over_the_copilot_connection() -> None:
    assert routed_family(project_config=CONFIG, harness="copilot", executor_auth=object()) is None


def test_a_copilot_connection_does_not_route_other_harnesses() -> None:
    for harness in ("claude-native", "codex", "acp:other"):
        assert routed_family(project_config=CONFIG, harness=harness, executor_auth=None) is None


class _Flags:
    def enabled(self, _feature: object) -> bool:
        return True


class _Projects:
    def get(self, _project_id: str, *, user_id: str | None) -> SimpleNamespace:
        return SimpleNamespace(config=CONFIG)


def _spec(harness: str) -> SimpleNamespace:
    # What the spec parser yields for a ``harness: acp:copilot-cli`` agent.
    return SimpleNamespace(
        executor=SimpleNamespace(type="omnigent", config={"harness": harness}, auth=None)
    )


@pytest.mark.parametrize(
    ("declared", "label"),
    [("acp:copilot-cli", "copilot+isolated"), ("claude-native", None)],
)
async def test_an_acp_agent_is_routed_by_its_declared_harness_at_create(
    declared: str, label: str | None
) -> None:
    # The create route canonicalizes ``acp:copilot-cli`` to ``acp``; the slug still routes.
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(feature_flags=_Flags())))
    labels = await apply_project_connection_at_create(
        request=request,
        project_id="p1",
        project_store=_Projects(),
        user_id="alice",
        parent_session_id=None,
        sub_spec=None,
        own_spec=_spec(declared),
        agent=SimpleNamespace(),
        agent_cache=None,
        selected_harness=canonicalize_harness(declared),
        validated_launch_args=None,
        logger=logging.getLogger(__name__),
    )
    assert labels.get(PROJECT_CONNECTION_LABEL_KEY) == label
    assert (MANAGED_CONNECTION_LABEL_KEY in labels) == (label is not None)


def test_namespaced_harness_restores_the_acp_slug_only_for_acp() -> None:
    acp = _spec("acp:copilot-cli").executor
    assert namespaced_harness("acp", acp) == "acp:copilot-cli"
    assert namespaced_harness("acp:other", acp) == "acp:other"
    assert namespaced_harness("copilot", acp) == "copilot"
    assert namespaced_harness("acp", None) == "acp"
    assert namespaced_harness("acp", _spec("acp").executor) == "acp"


class _Service:
    """A managed-connection service holding one connection for one owner."""

    def __init__(self, models: list[dict[str, object]]) -> None:
        self.models = tuple(models)

    def get(self, connection_id: str, *, user_id: str | None) -> SimpleNamespace | None:
        if connection_id != CID or user_id != "alice":
            return None
        return SimpleNamespace(effective_models=lambda: self.models)


def test_managed_model_ids_put_the_default_first() -> None:
    service = _Service([{"id": "small"}, {"id": "large", "default": True}])
    assert managed_model_ids(service, CID, user_id="alice", family="copilot") == ["large", "small"]
    assert managed_model_ids(service, CID, user_id="bob", family="copilot") == []
    assert managed_model_ids(None, CID, user_id="alice", family="copilot") == []


def test_the_picker_of_a_bound_copilot_session_lists_the_connection_models() -> None:
    catalog = [{"id": "auto", "displayName": "Auto"}, {"id": "small", "displayName": "Small"}]
    service = _Service([{"id": "small"}, {"id": "gateway-model", "default": True}])
    rows = project_model_options(
        catalog,
        project_config=CONFIG,
        family="copilot",
        managed_connections=service,
        user_id="alice",
    )
    assert rows == [
        {"id": "gateway-model", "displayName": "gateway-model", "isDefault": True},
        {"id": "small", "displayName": "Small", "isDefault": False},
    ]
    # An unbound session keeps the harness catalog.
    assert project_model_options(catalog, project_config={}, family="copilot") == catalog


ENFORCED = {"connections": {"copilot": {**MANAGED, "enforce": True}}}


@pytest.mark.parametrize(
    "launch_args",
    [
        ["--model", "team-gpt", "--effort", "high", "--allow-all-tools"],
        ["--allow-tool=shell(git:*)", "--deny-tool", "shell(git push)", "--add-dir", "docs"],
        ["-n", "my session", "-i", "Fix the bug", "--mode=plan", "--no-auto-update"],
        ["-sC", "docs", "-nCat", "--no-remote", "--yolo", "-"],
        ["--name=x", "--", "--connect"],
        # What follows an option that needs a value is that value.
        ["-p", "-1", "--name", "-x", "-sn", "-y", "-i", "--connect"],
    ],
)
def test_an_enforced_connection_takes_the_options_that_stay_on_it(launch_args: list[str]) -> None:
    require_applicable_connection(
        project_config=ENFORCED,
        harness="copilot-native",
        executor_auth=None,
        launch_args=launch_args,
    )


@pytest.mark.parametrize("windows_server", [True, False])
@pytest.mark.parametrize(
    "command",
    [
        r"C:\Tools\copilot.exe --acp",
        r"'C:\Program Files\gh\copilot.cmd' --acp",
        r"\\files.example.com\tools\copilot.exe --acp",
        "/opt/gh/copilot --acp",
    ],
)
def test_a_hosts_command_names_the_same_program_on_every_server(
    command: str, windows_server: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("omnigent._platform.IS_WINDOWS", windows_server)
    executor = _spec("acp:mine").executor
    executor.config["acp_agent"] = {"name": "Mine", "command": command}

    assert namespaced_harness("acp:mine", executor) == "acp:copilot-cli"


@pytest.mark.parametrize(
    ("declared", "embedded", "harness"),
    [
        ("acp:copilot-cli--review", None, "acp:copilot-cli--review"),
        ("acp:mine", "copilot --acp --model x", "acp:copilot-cli"),
        # The command runs, not the slug the spec declares, so this one is refused.
        ("acp:copilot-cli", "other-agent acp", "acp"),
        ("acp:copilot-acp", None, "acp:copilot-acp"),
        # An older host names any agent so; the server cannot know its program.
        ("acp:copilot-cli-helper", None, "acp:copilot-cli-helper"),
    ],
)
@pytest.mark.parametrize("canonical", [True, False])
def test_an_enforced_connection_follows_the_program(
    declared: str, embedded: str | None, harness: str, canonical: bool
) -> None:
    executor = _spec(declared).executor
    if embedded:
        executor.config["acp_agent"] = {"name": "Mine", "command": embedded}

    found = namespaced_harness("acp" if canonical else declared, executor)

    assert found == harness
    routed = harness in ("acp:copilot-cli", "acp:copilot-cli--review")
    with contextlib.nullcontext() if routed else pytest.raises(ProjectConnectionError):
        require_applicable_connection(
            project_config=ENFORCED, harness=found, executor_auth=None, launch_args=None
        )
