"""Same-agent forks resolve the current managed route."""

from types import SimpleNamespace

import pytest

from omnigent._fork import project_connection_fork
from omnigent._fork.project_connection_fork import ForkConnection, connect_fork, fork_connection
from omnigent.project_connections import MANAGED_CONNECTION_LABEL_KEY, PROJECT_CONNECTION_LABEL_KEY
from tests.test_fork_review_enforce import CID, _config, _Flags, _Projects


@pytest.mark.parametrize(
    ("bound", "auth", "expected"),
    [(True, None, CID), (False, None, None), (True, "explicit", None)],
)
async def test_same_agent_managed_route(
    bound: bool, auth: str | None, expected: str | None
) -> None:
    source = {
        PROJECT_CONNECTION_LABEL_KEY: "codex+isolated",
        MANAGED_CONNECTION_LABEL_KEY: "a" * 32,
    }
    spec = SimpleNamespace(executor=SimpleNamespace(auth=auth, type="codex"))
    result = await fork_connection(
        request=SimpleNamespace(
            headers={}, app=SimpleNamespace(state=SimpleNamespace(feature_flags=_Flags()))
        ),
        project_store=_Projects(_config("codex") if bound else {}),
        project_id="project",
        user_id="owner",
        source_labels=source,
        switching_agent=False,
        base_agent=SimpleNamespace(id="agent", bundle_location="bundle", operator_authored=False),
        agent_cache=SimpleNamespace(load=lambda *args, **kwargs: SimpleNamespace(spec=spec)),
        harness="codex",
        launch_args=None,
    )
    assert source.keys() <= result.dropped_label_keys
    if expected is None:
        assert not result.labels
    else:
        assert result.labels and result.labels[MANAGED_CONNECTION_LABEL_KEY] == expected


@pytest.mark.parametrize("routed_args", [None, ["--routed"]])
@pytest.mark.parametrize(
    ("override", "switching_agent", "started_with"),
    [
        ((["--picked"], True), False, ["--picked"]),
        ((["--picked"], True), True, ["--picked"]),
        # The fork dialog cleared the arguments: the source's do not come back.
        ((None, True), False, None),
        ((None, False), False, ["--from-source"]),
        # Another agent's CLI does not know the source's flags.
        ((None, False), True, None),
    ],
)
async def test_the_connection_starts_from_the_forks_own_launch_args(
    monkeypatch: pytest.MonkeyPatch,
    override: tuple[list[str] | None, bool],
    switching_agent: bool,
    started_with: list[str] | None,
    routed_args: list[str] | None,
) -> None:
    seen: dict[str, object] = {}

    async def resolve(**kwargs: object) -> ForkConnection:
        seen.update(kwargs)
        return ForkConnection(frozenset({"routed"}), {"route": "codex"}, routed_args)

    monkeypatch.setattr(project_connection_fork, "fork_connection", resolve)
    labels = {"kept": "1", "route": "old"}
    result = await connect_fork(
        request="request",
        project_store="projects",
        project_id="project",
        user_id="owner",
        source=SimpleNamespace(
            labels={"route": "source"},
            harness_override="claude-sdk",
            terminal_launch_args=["--from-source"],
        ),
        switching_agent=switching_agent,
        base_agent="agent",
        agent_cache="cache",
        continuation_harness=None,
        copy_model_settings=True,
        launch_args=override,
        dropped_label_keys=frozenset({"already"}),
        extra_labels=labels,
    )
    assert seen == {
        "request": "request",
        "project_store": "projects",
        "project_id": "project",
        "user_id": "owner",
        "source_labels": {"route": "source"},
        "switching_agent": switching_agent,
        "base_agent": "agent",
        "agent_cache": "cache",
        "harness": "claude-sdk",
        "launch_args": started_with,
    }
    expected = override if routed_args is None else (routed_args, True)
    assert result == (frozenset({"already", "routed"}), *expected)
    assert labels == {"kept": "1", "route": "codex"}
