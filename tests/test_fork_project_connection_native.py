"""What a project connection adds to a native Claude or Codex launch."""

from __future__ import annotations

import inspect
import json
import logging
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from omnigent._fork import project_connection_native
from omnigent._fork.project_connection_native import (
    ClaudeConnectionLaunch,
    CodexConnectionLaunch,
)
from omnigent.gateway_models import AUTH_SUBSCRIPTION, AUTH_VIRTUAL_KEY
from omnigent.harnesses.claude_native import bridge
from omnigent.project_connections import ProjectConnectionError
from omnigent.runner.managed_connection_delivery import (
    CODEX_KEY_ENV,
    CODEX_PROVIDER_ID,
    DeliveredConnection,
)

_GATEWAY = "https://gateway.example.com/v1"
_MODELS = (
    {"id": "sonnet-team", "anthropic_id": "claude-sonnet-team", "family": "claude"},
    {"id": "openai:gpt-5", "family": "codex", "default": True},
    {"id": "openai:gpt-5-mini", "family": "codex"},
)


def _routing(project: str | None, managed: str | None) -> Any:
    return SimpleNamespace(project_connection=project, managed_connection=managed)


def _empty_settings(tmp_path: Path) -> Path:
    settings = tmp_path / "settings.json"
    settings.write_text("{}", encoding="utf-8")
    return settings


@pytest.fixture
def fetched(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Deliver a fake connection; returns the fetched connection ids, mode set by id."""
    calls: list[str] = []

    async def fetch(connection_id: str, **kwargs: Any) -> DeliveredConnection:
        assert kwargs == {"session_id": "conv_1", "server_url": "http://server.example"}
        calls.append(connection_id)
        mode = AUTH_SUBSCRIPTION if connection_id == "own-login" else AUTH_VIRTUAL_KEY
        return DeliveredConnection(
            connection_id,
            _GATEWAY,
            "key-1",
            _MODELS,
            auth_mode=mode,
            openai_base_url="https://gateway.example.com/openai",
        )

    monkeypatch.setattr(project_connection_native, "fetch_managed_connection", fetch)
    return calls


@pytest.fixture
def bridge_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A bridge dir ``augment_claude_args`` accepts."""
    monkeypatch.setattr(bridge, "_TRUSTED_PARENT", tmp_path)
    monkeypatch.setattr(bridge, "_BRIDGE_ROOT", tmp_path)
    return tmp_path / "conv_1"


def _settings_values(args: list[str]) -> list[str]:
    return [args[index + 1] for index, arg in enumerate(args) if arg == "--settings"]


def _project_settings(tmp_path: Path) -> Path:
    project = tmp_path / "project-settings.json"
    project.write_text(
        json.dumps(
            {
                "env": {"ANTHROPIC_BASE_URL": "https://elsewhere.example.com"},
                "model": "m",
                "cleanupPeriodDays": 7,
            }
        ),
        encoding="utf-8",
    )
    return project


async def test_an_unrouted_claude_launch_keeps_upstreams_values(fetched: list[str]) -> None:
    launch = ClaudeConnectionLaunch(_routing(None, None), "conv_1", "http://server.example")

    assert await launch.launch_model("opus", "picked") == "opus"
    assert launch.env_unset(["CLAUDECODE"]) == ["CLAUDECODE"]
    assert await launch.terminal_env(Path("unused")) == {}
    assert fetched == []
    assert launch.pin_settings(["--settings", "unread.json"]) == ["--settings", "unread.json"]


async def test_a_managed_claude_launch_runs_on_the_connections_key_and_model(
    fetched: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        project_connection_native,
        "claude_config_dir_env",
        lambda bridge_dir: {"CLAUDE_CONFIG_DIR": str(bridge_dir / "config")},
    )
    launch = ClaudeConnectionLaunch(
        _routing("claude+isolated", "conn-1"), "conv_1", "http://server.example"
    )

    for requested, expected in (
        ("anthropic:claude-opus-5", "anthropic:claude-opus-5"),
        ("sonnet", "claude-sonnet-team"),
        (None, "claude-sonnet-team"),
    ):
        assert await launch.launch_model("opus", requested) == expected
    assert fetched == ["conn-1"] * 3
    launch.pin_settings(["--settings", str(_empty_settings(tmp_path))])
    env = await launch.terminal_env(tmp_path)
    assert env["CLAUDE_CONFIG_DIR"] == str(tmp_path / "config")
    assert env["ANTHROPIC_AUTH_TOKEN"] == "key-1"
    assert env["ANTHROPIC_BASE_URL"] == _GATEWAY
    unset = launch.env_unset(["CLAUDECODE"])
    assert unset[0] == "CLAUDECODE"
    # Ambient credentials go; the variables the connection sets itself stay.
    assert "CLAUDE_CODE_OAUTH_TOKEN" in unset
    assert "ANTHROPIC_AUTH_TOKEN" not in unset and "ANTHROPIC_API_KEY" not in unset


async def test_a_routed_launch_folds_its_settings_into_omnigents_and_pins_the_endpoint(
    fetched: list[str], tmp_path: Path, bridge_dir: Path
) -> None:
    launch = ClaudeConnectionLaunch(
        _routing("claude", "conn-1"), "conv_1", "http://server.example"
    )
    await launch.launch_model(None, None)
    project = _project_settings(tmp_path)
    augmented = bridge.augment_claude_args(("--settings", str(project)), bridge_dir=bridge_dir)

    args = launch.pin_settings(augmented)

    (ours,) = _settings_values(args)
    assert ours == _settings_values(augmented)[-1]
    written = json.loads(Path(ours).read_text(encoding="utf-8"))
    assert written["model"] == "m" and "hooks" in written
    # The managed endpoint wins over the routed file's own.
    assert written["env"]["ANTHROPIC_BASE_URL"] == _GATEWAY
    assert "key-1" not in json.dumps(written)


def _fail_write(path: Path, payload: object) -> None:
    raise PermissionError("denied")


@pytest.mark.parametrize(
    "fault",
    ["project-file-missing", "omnigent-file-damaged", "omnigent-file-unwritable"],
)
async def test_a_routed_launch_refuses_settings_it_cannot_merge(
    fault: str, tmp_path: Path, bridge_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    launch = ClaudeConnectionLaunch(_routing("claude", None), "conv_1", "http://server.example")
    project = (
        tmp_path / "missing.json" if fault == "project-file-missing" else _empty_settings(tmp_path)
    )
    augmented = bridge.augment_claude_args(("--settings", str(project)), bridge_dir=bridge_dir)
    if fault == "omnigent-file-damaged":
        Path(_settings_values(augmented)[-1]).write_text("{not json", encoding="utf-8")
    if fault == "omnigent-file-unwritable":
        monkeypatch.setattr(bridge, "_write_json_file", _fail_write)

    with pytest.raises(ProjectConnectionError):
        launch.pin_settings(augmented)


async def test_a_routed_launch_without_the_pin_gets_no_terminal_env(fetched: list[str]) -> None:
    launch = ClaudeConnectionLaunch(
        _routing("claude", "conn-1"), "conv_1", "http://server.example"
    )
    await launch.launch_model(None, None)

    with pytest.raises(RuntimeError, match="pin_settings"):
        await launch.terminal_env(Path("unused"))


async def test_the_runners_managed_claude_launch_pins_the_endpoint_in_its_settings(
    tmp_path: Path, bridge_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The real auto-create path launches the managed key with its endpoint pinned."""
    from unittest.mock import AsyncMock, Mock

    import httpx

    from omnigent.harnesses.claude_native import diagnostics
    from omnigent.project_connections import (
        MANAGED_CONNECTION_LABEL_KEY,
        PROJECT_CONNECTION_LABEL_KEY,
    )
    from omnigent.runner.native import orchestration
    from omnigent.runner.resource_registry import SessionResourceRegistry
    from omnigent.runner.session_init_protocol import (
        SESSION_INIT_PROTOCOL_VERSION,
        RunnerSessionInitEnvelope,
        RunnerSessionInitSnapshot,
    )

    async def fetch(connection_id: str, **kwargs: Any) -> DeliveredConnection:
        return DeliveredConnection(connection_id, _GATEWAY, "key-1", _MODELS)

    monkeypatch.setattr(project_connection_native, "fetch_managed_connection", fetch)
    monkeypatch.setattr("omnigent.inference_config.load_runtime_inference_config", dict)
    monkeypatch.setattr("omnigent.config.load_effective_config", dict)
    monkeypatch.setattr(orchestration, "resolve_cli_binary", lambda _: None)
    monkeypatch.setattr(diagnostics, "ClaudeDebugLogFollower", lambda _: Mock())
    registry = Mock(spec=SessionResourceRegistry)
    registry.client_surface_env.return_value = {}
    registry.launch_required_terminal.side_effect = RuntimeError("stop at launch")
    snapshot = RunnerSessionInitSnapshot(
        created_at=0,
        updated_at=0,
        workspace=str(tmp_path),
        labels={PROJECT_CONNECTION_LABEL_KEY: "claude", MANAGED_CONNECTION_LABEL_KEY: "conn-1"},
        terminal_launch_args=["--settings", str(_project_settings(tmp_path))],
    )

    with pytest.raises(RuntimeError, match="stop at launch"):
        await orchestration._auto_create_claude_terminal(
            "conv_1",
            registry,
            Mock(),
            server_client=AsyncMock(spec=httpx.AsyncClient),
            session_init=RunnerSessionInitEnvelope(
                protocol_version=SESSION_INIT_PROTOCOL_VERSION,
                server_version="test",
                session_id="conv_1",
                agent_id="agent",
                snapshot=snapshot,
            ),
            auth_token_factory=lambda: None,
            resolve_launch_config=AsyncMock(return_value=None),
        )

    spec = registry.launch_required_terminal.await_args.kwargs["spec"]
    assert spec.env["ANTHROPIC_AUTH_TOKEN"] == "key-1"
    (settings_path,) = _settings_values(list(spec.args))
    settings = json.loads(Path(settings_path).read_text(encoding="utf-8"))
    assert settings["env"]["ANTHROPIC_BASE_URL"] == _GATEWAY
    # The routed settings file is folded in, not passed where Claude would drop it.
    assert settings["cleanupPeriodDays"] == 7


async def test_a_subscription_claude_launch_keeps_the_hosts_login(
    fetched: list[str], tmp_path: Path
) -> None:
    launch = ClaudeConnectionLaunch(
        _routing("claude+isolated", "own-login"), "conv_1", "http://server.example"
    )
    await launch.launch_model(None, None)
    launch.pin_settings(["--settings", str(_empty_settings(tmp_path))])

    env = await launch.terminal_env(tmp_path)
    assert "CLAUDE_CONFIG_DIR" not in env and "ANTHROPIC_AUTH_TOKEN" not in env
    unset = launch.env_unset([])
    assert "CLAUDE_CODE_OAUTH_TOKEN" not in unset and "ANTHROPIC_API_KEY" in unset


async def test_an_unrouted_codex_launch_keeps_upstreams_values(fetched: list[str]) -> None:
    launch = CodexConnectionLaunch(_routing(None, None), "conv_1", "http://server.example")
    server = SimpleNamespace(env={"OPENAI_API_KEY": "mine"}, drop_credential_files=False)

    assert launch.provider is None
    assert await launch.config_overrides("gpt-pick") == []
    launch.apply_env(server)
    assert server.env == {"OPENAI_API_KEY": "mine"} and server.drop_credential_files is False
    assert fetched == []


@pytest.mark.parametrize(("connection", "drops_login"), [("conn-1", True), ("own-login", False)])
async def test_a_managed_codex_launch_gets_the_key_only_in_its_environment(
    fetched: list[str], connection: str, drops_login: bool
) -> None:
    launch = CodexConnectionLaunch(
        _routing("codex+isolated", connection), "conv_1", "http://server.example"
    )
    server = SimpleNamespace(env={"OPENAI_API_KEY": "mine", "KEEP": "1"})

    assert launch.provider == CODEX_PROVIDER_ID
    prefix = "" if not drops_login else "openai:"
    for requested, expected in (
        (None, f"{prefix}gpt-5"),
        ("gpt-5-mini", f"{prefix}gpt-5-mini"),
        ("gpt-6", "gpt-6"),
    ):
        overrides = await launch.config_overrides(requested)
        assert f'model_provider="{CODEX_PROVIDER_ID}"' in overrides
        assert f'model="{expected}"' in overrides
        assert any('wire_api="responses"' in override for override in overrides)
        assert not any("key-1" in override for override in overrides)
    launch.apply_env(server)
    assert server.env == {"KEEP": "1", CODEX_KEY_ENV: "key-1"}
    assert server.drop_credential_files is drops_login
    assert fetched == [connection] * 3


async def test_a_codex_clone_is_restamped_only_for_a_managed_connection(
    tmp_path: Path,
) -> None:
    rollout = tmp_path / "rollout.jsonl"
    meta = {"type": "session_meta", "payload": {"id": "t1", "model_provider": "openai"}}
    rollout.write_text(json.dumps(meta) + "\n", encoding="utf-8")

    def provider() -> str:
        first = rollout.read_text(encoding="utf-8").splitlines()[0]
        return str(json.loads(first)["payload"]["model_provider"])

    await CodexConnectionLaunch(_routing("codex", None), "conv_1", "u").restamp_clone(rollout)
    assert provider() == "openai"
    managed = CodexConnectionLaunch(_routing("codex", "conn-1"), "conv_1", "u")
    await managed.restamp_clone(None)
    await managed.restamp_clone(rollout)
    assert provider() == CODEX_PROVIDER_ID


def test_each_filtered_logger_name_is_an_orchestration_function_logging_the_stack() -> None:
    """The refusal filter matches by function name; re-point it if upstream renames these."""
    from omnigent.runner.native import orchestration

    for name in project_connection_native._START_FAILURE_LOGGERS:
        function = inspect.unwrap(getattr(orchestration, name))
        assert inspect.isfunction(function) and function.__code__.co_name == name, name
        assert "_logger.exception(" in inspect.getsource(function), (
            f"{name} no longer logs the start failure with _logger.exception; "
            "update _START_FAILURE_LOGGERS to the function that does"
        )


def test_a_refusal_through_the_runners_logger_is_logged_once_without_its_stack() -> None:
    from omnigent.runner.native import orchestration

    logger = orchestration._logger
    records: list[logging.LogRecord] = []
    handler = logging.Handler()
    handler.emit = records.append  # type: ignore[method-assign]
    logger.addHandler(handler)
    refusal = ProjectConnectionError("The connection stores no key for Claude.")

    def _launch_native_terminal() -> None:  # a filtered start-failure logger
        try:
            raise refusal
        except ProjectConnectionError:
            logger.exception("Failed to auto-create claude terminal")

    try:
        payload = orchestration._native_terminal_start_error_payload(
            refusal, "Claude", session_id="conv_1"
        )
        _launch_native_terminal()
        try:
            raise ValueError("another failure")
        except ValueError as error:
            logger.warning("Unrelated failure", exc_info=error)
    finally:
        logger.removeHandler(handler)

    assert refusal.message in payload["message"]
    (start_failure, unrelated) = records
    assert refusal.message in start_failure.getMessage()
    assert start_failure.exc_info is None
    assert unrelated.exc_info is not None
