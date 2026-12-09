"""The Claude SDK and Codex SDK harnesses take a managed project connection, not a native one."""

from __future__ import annotations

import pytest

from omnigent.project_connections import (
    ProjectConnectionError,
    apply_connection_to_launch_args,
    routed_family,
    with_connection,
)

CID = "0123456789abcdef0123456789abcdef"
SDK_HARNESSES = [("claude-sdk", "claude"), ("codex", "codex")]
NATIVE = {
    "claude": {"source": "harness-native", "claude_settings": "~/team.json"},
    "codex": {"source": "harness-native", "codex_profile": "team-a"},
}


@pytest.mark.parametrize(("harness", "family"), SDK_HARNESSES)
def test_an_enforced_managed_connection_routes_the_sdk_harness(harness: str, family: str) -> None:
    config = with_connection({}, family, {"source": "managed", "connection_id": CID})
    args = apply_connection_to_launch_args(
        project_config=config, harness=harness, executor_auth=None, launch_args=["--x"]
    )
    assert args == ["--x"]
    assert (
        routed_family(project_config=config, harness=harness, executor_auth=None, launch_args=args)
        == family
    )


@pytest.mark.parametrize(("harness", "family"), SDK_HARNESSES)
def test_an_enforced_native_connection_still_refuses_the_sdk_harness(
    harness: str, family: str
) -> None:
    config = with_connection({}, family, NATIVE[family])
    with pytest.raises(ProjectConnectionError, match="cannot be applied"):
        apply_connection_to_launch_args(
            project_config=config, harness=harness, executor_auth=None, launch_args=None
        )


@pytest.mark.parametrize(("harness", "family"), SDK_HARNESSES)
def test_an_unenforced_native_connection_leaves_the_sdk_harness_unrouted(
    harness: str, family: str
) -> None:
    config = with_connection({}, family, {**NATIVE[family], "enforce": False})
    args = apply_connection_to_launch_args(
        project_config=config, harness=harness, executor_auth=None, launch_args=None
    )
    assert args is None
    assert (
        routed_family(project_config=config, harness=harness, executor_auth=None, launch_args=args)
        is None
    )


@pytest.mark.parametrize(("harness", "family"), SDK_HARNESSES)
def test_an_explicit_agent_auth_wins_over_a_managed_sdk_connection(
    harness: str, family: str
) -> None:
    config = with_connection({}, family, {"source": "managed", "connection_id": CID})
    assert (
        routed_family(
            project_config=config, harness=harness, executor_auth=object(), launch_args=None
        )
        is None
    )
