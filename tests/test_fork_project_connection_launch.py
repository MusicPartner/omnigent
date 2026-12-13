"""A routed session launches as upstream while ``project_connections`` is off."""

from __future__ import annotations

from collections.abc import Iterator
from types import SimpleNamespace

import pytest
from fastapi import FastAPI

from omnigent._fork import project_connection_launch
from omnigent._fork.central_settings.state import CentralSettings
from omnigent._fork.server_app import ForkServer
from omnigent.entities import Conversation
from omnigent.runner import session_init_protocol
from omnigent.server import runner_session_init
from omnigent.server.feature_flags import resolve_feature_flags
from omnigent.server.routes._sessions import helpers, orchestration
from omnigent.server.routes.sessions import routes_core

ROUTED = {
    "omnigent.project_connection": "codex+isolated",
    "omnigent.managed_connection": "0" * 32,
    "omnigent.ui": "terminal",
}


@pytest.fixture()
def server_state() -> Iterator[None]:
    before = project_connection_launch.server_enabled()
    yield
    project_connection_launch.configure_server(before)


def _session(labels: dict[str, str], args: list[str] | None) -> Conversation:
    return Conversation(
        id="s",
        created_at=1,
        updated_at=1,
        root_conversation_id="s",
        agent_id="ag",
        labels=labels,
        terminal_launch_args=args,
    )


@pytest.mark.parametrize(
    ("args", "family", "kept"),
    [
        (["--model", "m", "--profile", "team-a"], "codex", ["--model", "m"]),
        (["-p", "team-a", "--", "--profile", "x"], "codex", ["--", "--profile", "x"]),
        (["--settings=/s.json", "--resume"], "claude", ["--resume"]),
        (["--settings", "/s.json"], "codex", ["--settings", "/s.json"]),
        (["--profile", "team-a"], None, ["--profile", "team-a"]),
    ],
)
def test_only_the_routing_familys_selector_is_removed(
    args: list[str], family: str | None, kept: list[str]
) -> None:
    assert project_connection_launch.without_selector_args(args, family) == kept


def test_runner_gets_no_routing_while_the_feature_is_off(server_state: None) -> None:
    session = _session(ROUTED, ["--profile", "team-a", "--yolo"])

    project_connection_launch.configure_server(False)
    snapshot = session_init_protocol.build_runner_session_init_payload(session, server_version="1")
    off = snapshot["session_init"]["snapshot"]  # type: ignore[index]
    assert off["labels"] == {"omnigent.ui": "terminal"}
    assert off["terminal_launch_args"] == ["--yolo"]
    # The stored session keeps its routing for when the feature is back on.
    assert session.labels == ROUTED

    for state in (True, None):
        project_connection_launch.configure_server(state)
        payload = session_init_protocol.build_runner_session_init_payload(
            session, server_version="1"
        )
        assert payload["session_init"]["snapshot"]["labels"] == ROUTED  # type: ignore[index]


def test_every_server_caller_uses_the_wrapped_builder() -> None:
    wrapped = session_init_protocol.build_runner_session_init_payload
    assert hasattr(wrapped, "__fork_original__")
    for module in (orchestration, routes_core, helpers, runner_session_init):
        assert module.build_runner_session_init_payload is wrapped


def test_the_server_seam_records_the_feature_state(server_state: None) -> None:
    for features, expected in (("project_connections", True), ("", False)):
        flags = resolve_feature_flags({"OMNIGENT_FEATURES": features})
        fork_server = ForkServer(
            {}, flags, None, CentralSettings(store=None, feature_enabled=flags.enabled, pins={})
        )
        fork_server.install(
            FastAPI(),
            project_store=None,
            conversation_store=SimpleNamespace(),  # type: ignore[arg-type]
            auth_provider=None,
            host_registry=SimpleNamespace(),  # type: ignore[arg-type]
            host_store=None,
            managed_connections=None,
            runner_router=SimpleNamespace(),  # type: ignore[arg-type]
        )
        assert project_connection_launch.server_enabled() is expected
