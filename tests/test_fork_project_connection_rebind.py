"""Same-agent forks resolve the current managed route."""

from types import SimpleNamespace

import pytest

from omnigent._fork import project_connection_fork
from omnigent._fork.project_connection_fork import ForkConnection, connect_fork, fork_connection
from omnigent.project_connections import MANAGED_CONNECTION_LABEL_KEY, PROJECT_CONNECTION_LABEL_KEY
from tests.test_fork_review_enforce import CID, _config, _Flags, _Projects


@pytest.mark.parametrize(
    ("bound", "auth", "expected"),
    [(True, None, CID), (False, None, None), (False, "explicit", None)],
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
) -> None:
    seen: dict[str, object] = {}

    async def resolve(**kwargs: object) -> ForkConnection:
        seen.update(kwargs)
        return ForkConnection(frozenset({"routed"}), {"route": "codex"})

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
    assert result == (frozenset({"already", "routed"}), *override)
    assert labels == {"kept": "1", "route": "codex"}


_UNSET = (None, False)


@pytest.mark.parametrize("bound", [True, False])
@pytest.mark.parametrize(
    ("family", "stored", "override", "expected"),
    [
        ("codex", ["--search", "--profile", "team-a"], _UNSET, (["--search"], True)),
        ("codex", ["-p", "team-a"], _UNSET, ([], True)),
        (
            "claude",
            ["--settings=/s.json", "--", "--settings"],
            _UNSET,
            (["--", "--settings"], True),
        ),
        # A continuation hands over the source's arguments without its session id.
        (
            "claude",
            ["--session-id", "old", "--settings", "/s.json"],
            (["--settings", "/s.json"], True),
            ([], True),
        ),
        ("codex", ["--search"], _UNSET, _UNSET),
        ("codex", None, _UNSET, _UNSET),
    ],
)
async def test_a_fork_leaves_the_flag_of_the_hosts_configuration_behind(
    bound: bool,
    family: str,
    stored: list[str] | None,
    override: tuple[list[str] | None, bool],
    expected: tuple[list[str] | None, bool],
) -> None:
    """The project enforces a managed connection, or binds nothing."""
    dropped, args, args_set, labels = await _fork_of(
        {PROJECT_CONNECTION_LABEL_KEY: f"{family}+isolated"}, family, stored, override, bound=bound
    )
    assert (args, args_set) == expected
    assert PROJECT_CONNECTION_LABEL_KEY in dropped
    assert labels.get(MANAGED_CONNECTION_LABEL_KEY) == (CID if bound else None)


@pytest.mark.parametrize(
    ("labels", "override", "fork"),
    [
        ({}, _UNSET, {}),
        (
            {PROJECT_CONNECTION_LABEL_KEY: "codex", MANAGED_CONNECTION_LABEL_KEY: "a" * 32},
            _UNSET,
            {},
        ),
        # The person picks another profile for the fork.
        ({PROJECT_CONNECTION_LABEL_KEY: "codex"}, (["--profile", "mine"], True), {}),
        # Another agent takes no arguments from the source, only the person's.
        (
            {PROJECT_CONNECTION_LABEL_KEY: "codex"},
            (["--profile", "team-a"], True),
            {"switching_agent": True},
        ),
        ({PROJECT_CONNECTION_LABEL_KEY: "codex"}, _UNSET, {"enabled": False}),
    ],
)
async def test_a_fork_keeps_every_other_profile_argument(
    labels: dict[str, str], override: tuple[list[str] | None, bool], fork: dict[str, bool]
) -> None:
    stored = ["--profile", "team-a"]
    _, args, args_set, _ = await _fork_of(labels, "codex", stored, override, bound=False, **fork)
    assert (args, args_set) == override


async def _fork_of(
    source_labels: dict[str, str],
    family: str,
    stored: list[str] | None,
    override: tuple[list[str] | None, bool],
    *,
    bound: bool,
    enabled: bool = True,
    switching_agent: bool = False,
) -> tuple[frozenset[str], list[str] | None, bool, dict[str, str]]:
    flags = SimpleNamespace(enabled=lambda _feature: enabled)
    labels: dict[str, str] = {}
    result = await connect_fork(
        request=SimpleNamespace(
            headers={}, app=SimpleNamespace(state=SimpleNamespace(feature_flags=flags))
        ),
        project_store=_Projects(_config(family) if bound else {}),
        project_id="project",
        user_id="owner",
        source=SimpleNamespace(
            labels=source_labels,
            harness_override=f"{family}-native",
            terminal_launch_args=stored,
        ),
        switching_agent=switching_agent,
        base_agent=SimpleNamespace(id="agent", bundle_location=None),
        agent_cache=None,
        continuation_harness=None,
        copy_model_settings=True,
        launch_args=override,
        dropped_label_keys=frozenset(),
        extra_labels=labels,
    )
    return (*result, labels)
