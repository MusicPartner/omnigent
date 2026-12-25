"""The Claude SDK and Codex SDK harnesses take a managed project connection."""

from __future__ import annotations

import pytest

from omnigent.project_connections import (
    apply_connection_to_launch_args,
    routed_family,
    with_connection,
)

CID = "0123456789abcdef0123456789abcdef"
SDK_HARNESSES = [("claude-sdk", "claude"), ("codex", "codex")]


@pytest.mark.parametrize(("harness", "family"), SDK_HARNESSES)
def test_an_enforced_managed_connection_routes_the_sdk_harness(harness: str, family: str) -> None:
    config = with_connection({}, family, {"source": "managed", "connection_id": CID})
    args = apply_connection_to_launch_args(
        project_config=config, harness=harness, executor_auth=None, launch_args=["--x"]
    )
    assert args == ["--x"]
    assert routed_family(project_config=config, harness=harness, executor_auth=None) == family


@pytest.mark.parametrize(("harness", "family"), SDK_HARNESSES)
def test_an_explicit_agent_auth_wins_over_a_managed_sdk_connection(
    harness: str, family: str
) -> None:
    config = with_connection({}, family, {"source": "managed", "connection_id": CID})
    assert routed_family(project_config=config, harness=harness, executor_auth=object()) is None
