"""What a project connection adds to a native Claude or Codex launch."""

from __future__ import annotations

import json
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
from omnigent.harnesses.claude_native import routed_settings
from omnigent.runner.managed_connection_delivery import (
    CODEX_KEY_ENV,
    CODEX_PROVIDER_ID,
    DeliveredConnection,
)

_GATEWAY = "https://gateway.example.com/v1"
_MODELS = ({"id": "sonnet-team", "family": "claude"},)


def _routing(project: str | None, managed: str | None) -> Any:
    return SimpleNamespace(project_connection=project, managed_connection=managed)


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


async def test_an_unrouted_claude_launch_keeps_upstreams_values(fetched: list[str]) -> None:
    launch = ClaudeConnectionLaunch(_routing(None, None), "conv_1", "http://server.example")

    assert await launch.launch_model("opus", "picked") == "opus"
    assert launch.env_unset(["CLAUDECODE"]) == ["CLAUDECODE"]
    assert await launch.terminal_env(Path("unused")) == {}
    assert fetched == []
    assert routed_settings._routed_launch.get() is False
    assert not routed_settings._settings_env.get()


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

    # The connection's own model replaces a pick it does not offer.
    assert await launch.launch_model("opus", "not-offered") == "sonnet-team"
    assert fetched == ["conn-1"]
    env = await launch.terminal_env(tmp_path)
    assert env["CLAUDE_CONFIG_DIR"] == str(tmp_path / "config")
    assert env["ANTHROPIC_AUTH_TOKEN"] == "key-1"
    assert env["ANTHROPIC_BASE_URL"] == _GATEWAY
    unset = launch.env_unset(["CLAUDECODE"])
    assert unset[0] == "CLAUDECODE"
    # Ambient credentials go; the variables the connection sets itself stay.
    assert "CLAUDE_CODE_OAUTH_TOKEN" in unset
    assert "ANTHROPIC_AUTH_TOKEN" not in unset and "ANTHROPIC_API_KEY" not in unset

    # The next augment call merges the routed settings and pins the endpoint in them.
    settings = tmp_path / "settings.json"
    settings.write_text("{}", encoding="utf-8")
    augment = routed_settings.wrap_augment_claude_args(
        lambda args, **_: [*args, "--settings", str(settings)], None
    )
    augment(("--model", "sonnet-team"))
    assert (
        json.loads(settings.read_text(encoding="utf-8"))["env"]["ANTHROPIC_BASE_URL"] == _GATEWAY
    )
    assert not routed_settings._settings_env.get()


async def test_a_subscription_claude_launch_keeps_the_hosts_login(
    fetched: list[str], tmp_path: Path
) -> None:
    launch = ClaudeConnectionLaunch(
        _routing("claude+isolated", "own-login"), "conv_1", "http://server.example"
    )
    await launch.launch_model(None, None)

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
    overrides = await launch.config_overrides(None)
    assert f'model_provider="{CODEX_PROVIDER_ID}"' in overrides
    assert not any("key-1" in override for override in overrides)
    launch.apply_env(server)
    assert server.env == {"KEEP": "1", CODEX_KEY_ENV: "key-1"}
    assert server.drop_credential_files is drops_login
    assert fetched == [connection]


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
