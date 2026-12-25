"""Copilot SDK spawn env: the permission mode, and a project connection over the host's setup."""

from collections.abc import Iterator
from pathlib import Path

import pytest
import yaml

from omnigent.errors import HarnessConfigurationError
from omnigent.project_connections import (
    MANAGED_CONNECTION_LABEL_KEY,
    PROJECT_CONNECTION_LABEL_KEY,
)
from omnigent.runner import harness_connection
from omnigent.runner.app import _build_spawn_env_from_spec
from omnigent.runner.managed_connection_delivery import DeliveredConnection
from omnigent.runtime import launch_contributions
from omnigent.runtime.launch_contributions import wrap_build_spawn_env
from omnigent.runtime.workflow import _build_copilot_spawn_env
from omnigent.spec.types import ApiKeyAuth
from tests.runtime.test_copilot_spawn_env import _make_spec

_SESSION = "conv_copilot_connection"
_GATEWAY = "https://gateway.example.com/v1"


@pytest.mark.parametrize("mode", [None, "auto", "bypassPermissions"])
def test_copilot_permission_mode_spawn_env(mode: str | None) -> None:
    spec = _make_spec(auth=ApiKeyAuth(api_key="fixture-token"))
    if mode is not None:
        spec.executor.config["permission_mode"] = mode

    env = wrap_build_spawn_env(lambda spec, harness: _build_copilot_spawn_env(spec))(
        spec, "copilot"
    )

    assert env.get("HARNESS_COPILOT_PERMISSION_MODE") == mode


@pytest.fixture()
def host_provider_without_a_model(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> Iterator[None]:
    """A host set to ``copilot.backend: provider`` whose provider names no default model."""
    config = {
        "copilot": {"backend": "provider", "provider": "router"},
        "providers": {
            "router": {
                "kind": "gateway",
                "openai": {
                    "base_url": "https://llm.example.com/v1",
                    "api_key_ref": "env:HOST_KEY",
                },
            }
        },
    }
    (tmp_path / "config.yaml").write_text(yaml.safe_dump(config))
    monkeypatch.setenv("OMNIGENT_CONFIG_HOME", str(tmp_path))
    monkeypatch.setenv("OMNIGENT_DISABLE_KEYRING", "1")
    monkeypatch.setenv("HOST_KEY", "host-key")
    yield
    launch_contributions.forget_session(_SESSION)


@pytest.mark.parametrize(
    ("enforced", "binding", "on_connection"),
    [
        (True, False, True),
        (False, False, True),
        # An unenforced connection gives way to the host's own inference binding.
        (False, True, False),
        (None, False, False),
    ],
    ids=["enforced", "not-enforced", "host-binding-wins", "no-connection"],
)
def test_a_project_connection_ignores_the_hosts_copilot_provider(
    host_provider_without_a_model: None,
    monkeypatch: pytest.MonkeyPatch,
    enforced: bool | None,
    binding: bool,
    on_connection: bool,
) -> None:
    monkeypatch.setattr(harness_connection, "binding_for_harness", lambda *_: binding or None)
    if enforced is not None:
        launch_contributions.note_session_labels(
            _SESSION,
            {
                PROJECT_CONNECTION_LABEL_KEY: "copilot+isolated",
                MANAGED_CONNECTION_LABEL_KEY: "conn-1",
            },
        )
        delivered = DeliveredConnection(
            "conn-1",
            _GATEWAY,
            "project-key",
            ({"id": "gpt-project", "harnesses": ["copilot"]},),
            enforced=enforced,
        )
        launch_contributions._sessions[_SESSION].route = harness_connection.connection_route(
            "copilot", "conn-1", delivered
        )

    def build() -> dict[str, str] | None:
        return _build_spawn_env_from_spec(_make_spec(model=None), "copilot", session_id=_SESSION)

    if not on_connection:
        with pytest.raises(HarnessConfigurationError, match="no default model"):
            build()
        return
    env = build()
    assert env is not None
    assert env["HARNESS_COPILOT_MODEL"] == "gpt-project"
    assert "llm.example.com" not in "".join(env.values())
    assert env["HARNESS_COPILOT_PROVIDER_BASE_URL"] == ""
