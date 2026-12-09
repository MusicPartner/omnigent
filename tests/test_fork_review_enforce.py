"""Enforce is a promise about every session in the project, whatever spelling it starts with."""

from __future__ import annotations

import pytest

from omnigent.project_connections import (
    ProjectConnectionError,
    apply_connection_to_launch_args,
    harness_family,
    routed_family,
)

CID = "0123456789abcdef0123456789abcdef"


def _config(family: str, *, enforce: bool = True) -> dict[str, object]:
    return {
        "connections": {
            family: {"source": "managed", "connection_id": CID, "enforce": enforce},
        }
    }


@pytest.mark.parametrize(
    ("harness", "family"),
    [
        ("claude", "claude"),
        ("github-copilot", "copilot"),
        ("claude-sdk", "claude"),
        ("acp:copilot-cli", "copilot"),
    ],
)
def test_harness_aliases_resolve_to_their_connection_family(harness: str, family: str) -> None:
    assert harness_family(harness) == family


@pytest.mark.parametrize(
    ("family", "harness"),
    [("claude", "claude"), ("copilot", "github-copilot")],
)
def test_an_alias_is_routed_like_its_canonical_harness(family: str, harness: str) -> None:
    config = _config(family)
    args = apply_connection_to_launch_args(
        project_config=config, harness=harness, executor_auth=None, launch_args=None
    )
    assert (
        routed_family(project_config=config, harness=harness, executor_auth=None, launch_args=args)
        == family
    )


def test_an_auto_harness_is_refused_when_the_project_enforces() -> None:
    with pytest.raises(ProjectConnectionError, match="enforces"):
        apply_connection_to_launch_args(
            project_config=_config("claude"),
            harness="auto",
            executor_auth=None,
            launch_args=None,
        )


def test_an_unresolved_harness_is_allowed_when_no_connection_enforces() -> None:
    assert (
        apply_connection_to_launch_args(
            project_config=_config("claude", enforce=False),
            harness="auto",
            executor_auth=None,
            launch_args=None,
        )
        is None
    )


def test_a_bare_acp_agent_is_refused_when_the_copilot_connection_enforces() -> None:
    with pytest.raises(ProjectConnectionError, match="copilot"):
        apply_connection_to_launch_args(
            project_config=_config("copilot"),
            harness="acp",
            executor_auth=None,
            launch_args=None,
        )


def test_a_named_other_acp_agent_is_not_a_copilot_session() -> None:
    assert (
        apply_connection_to_launch_args(
            project_config=_config("copilot"),
            harness="acp:other",
            executor_auth=None,
            launch_args=None,
        )
        is None
    )


def test_an_unrouted_session_cannot_move_into_an_enforcing_project() -> None:
    from omnigent.project_binding import refuse_move_into_enforcing_project

    with pytest.raises(ProjectConnectionError, match="enforces"):
        refuse_move_into_enforcing_project(routing_label_value=None, new_config=_config("codex"))


@pytest.mark.parametrize(
    ("label", "config"),
    [
        (None, _config("codex", enforce=False)),
        (None, None),
        (None, {}),
        ("codex", _config("codex")),
    ],
)
def test_other_moves_are_not_refused(label: str | None, config: dict[str, object] | None) -> None:
    from omnigent.project_binding import refuse_move_into_enforcing_project

    refuse_move_into_enforcing_project(routing_label_value=label, new_config=config)


class _Flags:
    def enabled(self, _feature: object) -> bool:
        return True


class _Projects:
    def __init__(self, config: dict[str, object]) -> None:
        self._config = config

    def get(self, _project_id: str, *, user_id: str | None) -> object:
        from types import SimpleNamespace

        return SimpleNamespace(config=self._config)


async def _fork(
    source_labels: dict[str, str], *, switching: bool, harness: str, config: dict[str, object]
) -> object:
    from types import SimpleNamespace

    from omnigent._fork.project_connection_fork import fork_connection

    return await fork_connection(
        request=SimpleNamespace(
            app=SimpleNamespace(state=SimpleNamespace(feature_flags=_Flags()))
        ),
        project_store=_Projects(config),
        project_id="p1",
        user_id="alice",
        source_labels=source_labels,
        switching_agent=switching,
        base_agent=SimpleNamespace(),
        agent_cache=None,
        harness=harness,
        launch_args=None,
    )


async def test_a_fork_to_another_agent_takes_that_harness_connection_not_the_sources() -> None:
    from omnigent.project_connections import (
        MANAGED_CONNECTION_LABEL_KEY,
        PROJECT_CONNECTION_LABEL_KEY,
    )

    claude_id = "fedcba9876543210fedcba9876543210"
    config = {
        "connections": {
            "codex": {"source": "managed", "connection_id": CID},
            "claude": {"source": "managed", "connection_id": claude_id},
        }
    }
    source = {PROJECT_CONNECTION_LABEL_KEY: "codex+isolated", MANAGED_CONNECTION_LABEL_KEY: CID}
    result = await _fork(source, switching=True, harness="claude-native", config=config)
    assert MANAGED_CONNECTION_LABEL_KEY in result.dropped_label_keys
    assert result.labels[MANAGED_CONNECTION_LABEL_KEY] == claude_id
    assert result.labels[PROJECT_CONNECTION_LABEL_KEY].startswith("claude")


async def test_a_same_agent_fork_of_a_routed_session_keeps_its_routing() -> None:
    from omnigent.project_connections import PROJECT_CONNECTION_LABEL_KEY

    source = {PROJECT_CONNECTION_LABEL_KEY: "codex"}
    result = await _fork(source, switching=False, harness="codex", config=_config("codex"))
    assert result.dropped_label_keys == frozenset()
    assert result.labels is None


async def test_a_fork_of_an_unrouted_session_in_an_enforcing_project_is_routed_or_refused() -> (
    None
):
    from omnigent.project_connections import MANAGED_CONNECTION_LABEL_KEY

    routed = await _fork({}, switching=False, harness="codex", config=_config("codex"))
    assert routed.labels[MANAGED_CONNECTION_LABEL_KEY] == CID
    with pytest.raises(ProjectConnectionError):
        await _fork({}, switching=False, harness="auto", config=_config("codex"))
