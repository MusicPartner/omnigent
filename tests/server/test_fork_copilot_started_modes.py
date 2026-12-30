"""The permission mode of Copilot sessions that a task, an agent, a file or Factory starts."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from omnigent._fork import copilot_started_modes as started
from omnigent._fork.copilot_modes import EXECUTION, LABEL, MODE
from omnigent._fork.unattended import _automatic_mode, fork_mode_labels
from omnigent.entities import Conversation
from omnigent.errors import OmnigentError
from omnigent.factory.role_launch import role_permission_args, role_relaunch_args
from omnigent.harness_plugins import factory_role_modes
from omnigent.native.permission_modes import PERMISSION_LAUNCH_ARGS, inherited_permission_mode
from omnigent.runner.identity import RUNNER_TUNNEL_TOKEN_HEADER
from omnigent.server.scheduled import fire, harness_settings
from omnigent.server.schemas import SessionCreateMetadata
from omnigent.stores.conversation_store import (
    CREATED_BY_SESSION_LABEL_KEY,
    ROLE_APPROVAL_REQUIRED_LABEL_KEY,
)
from tests.server.helpers import build_agent_bundle, create_test_agent

FORMS = ["copilot-native", "copilot", "acp:copilot-cli"]
_AGENT = SimpleNamespace(id="ag_1", bundle_location="ag_1/hash", operator_authored=False)


class _AgentCache:
    def __init__(self, harness: str, permission_mode: str | None = None) -> None:
        config = {"harness": harness}
        if permission_mode is not None:
            config["permission_mode"] = permission_mode
        self.executor = SimpleNamespace(type="omnigent", config=config)

    def load(self, *_args: Any, **_kwargs: Any) -> SimpleNamespace:
        return SimpleNamespace(spec=SimpleNamespace(executor=self.executor))


def _session(labels: dict[str, str] | None = None, **fields: Any) -> Conversation:
    return Conversation(
        id="conv_1",
        created_at=1,
        updated_at=1,
        root_conversation_id="conv_1",
        labels=labels or {},
        **fields,
    )


def _spec(permission_mode: str | None = None) -> SimpleNamespace:
    return SimpleNamespace(executor=_AgentCache("copilot", permission_mode).executor)


def _stored(labels: dict[str, str]) -> dict[str, str]:
    return {key: labels[key] for key in (LABEL, MODE, EXECUTION) if key in labels}


@pytest.mark.parametrize("harness", FORMS)
@pytest.mark.parametrize("mode", ["manual", "assisted", "plan"])
async def test_an_agent_names_the_mode_of_a_copilot_session_it_starts(
    policy_client: httpx.AsyncClient, harness: str, mode: str
) -> None:
    agent = await create_test_agent(
        policy_client, executor={"type": "omnigent", "config": {"harness": harness}}
    )
    body = {"agent_id": agent["id"], "permission_mode": mode}
    from_agent = {RUNNER_TUNNEL_TOKEN_HEADER: "runner-token"}
    top_level = await policy_client.post("/v1/sessions", json=body, headers=from_agent)
    child = await policy_client.post(
        "/v1/sessions", json={**body, "parent_session_id": agent["_session_id"]}
    )
    for created in (top_level, child):
        session = created.raise_for_status().json()
        assert _stored(session["labels"]) == started.mode_labels(harness, mode)
        assert session["permission_mode"] == mode
        assert not session.get("terminal_launch_args")


@pytest.mark.parametrize("harness", FORMS)
@pytest.mark.parametrize(
    "fields",
    [
        {"permission_mode": "allow-all"},
        {"permission_mode": "auto"},
        {"permission_mode": "assisted", "execution_mode": "autopilot"},
    ],
)
async def test_an_agent_cannot_start_a_copilot_session_that_skips_approval(
    policy_client: httpx.AsyncClient, harness: str, fields: dict[str, str]
) -> None:
    agent = await create_test_agent(
        policy_client, executor={"type": "omnigent", "config": {"harness": harness}}
    )
    response = await policy_client.post(
        "/v1/sessions",
        json={"agent_id": agent["id"], **fields},
        headers={RUNNER_TUNNEL_TOKEN_HEADER: "runner-token"},
    )
    assert response.status_code == 400, response.text


@pytest.mark.parametrize("harness", FORMS)
async def test_an_agent_cannot_loosen_the_mode_of_the_agent_it_starts(
    policy_client: httpx.AsyncClient, harness: str
) -> None:
    config = {"harness": harness, "permission_mode": "manual"}
    agent = await create_test_agent(policy_client, executor={"type": "omnigent", "config": config})
    response = await policy_client.post(
        "/v1/sessions",
        json={"agent_id": agent["id"], "permission_mode": "assisted"},
        headers={RUNNER_TUNNEL_TOKEN_HEADER: "runner-token"},
    )
    assert response.status_code == 400
    assert "This agent doesn't allow the permission mode Assisted" in response.text


@pytest.mark.parametrize("harness", FORMS)
@pytest.mark.parametrize(
    "picked,expected",
    [
        (None, ("assisted", "plan")),
        ("manual", ("manual", "agent")),
        ("plan", ("manual", "plan")),
        ("allow-all", ("allow-all", "agent")),
    ],
)
async def test_a_person_picks_the_mode_of_a_fork(
    policy_client: httpx.AsyncClient,
    harness: str,
    picked: str | None,
    expected: tuple[str, str],
) -> None:
    agent = await create_test_agent(
        policy_client, executor={"type": "omnigent", "config": {"harness": harness}}
    )
    body = {"agent_id": agent["id"], "permission_mode": "assisted", "execution_mode": "plan"}
    source = (await policy_client.post("/v1/sessions", json=body)).raise_for_status().json()
    fork = await policy_client.post(
        f"/v1/sessions/{source['id']}/fork", json={"permission_mode": picked} if picked else {}
    )
    labels = fork.raise_for_status().json()["labels"]
    assert _stored(labels) == {LABEL: harness, MODE: expected[0], EXECUTION: expected[1]}


@pytest.mark.parametrize(
    "config,picked,from_agent,message",
    [
        ({"harness": "copilot"}, "autopilot", False, "must be one of"),
        ({"harness": "claude-sdk"}, "manual", False, "on a GitHub Copilot agent"),
        # The person who reads the card chooses, and never the agent that shows it.
        ({"harness": "copilot"}, "allow-all", True, "for a person to choose"),
        ({"harness": "copilot"}, "assisted", True, "for a person to choose"),
        (
            {"harness": "copilot", "permission_mode": "manual"},
            "allow-all",
            False,
            "This agent doesn't allow the permission mode Allow all",
        ),
    ],
)
async def test_a_fork_refuses_a_mode_that_is_not_the_persons_to_pick(
    policy_client: httpx.AsyncClient,
    config: dict[str, str],
    picked: str,
    from_agent: bool,
    message: str,
) -> None:
    agent = await create_test_agent(policy_client, executor={"type": "omnigent", "config": config})
    created = await policy_client.post("/v1/sessions", json={"agent_id": agent["id"]})
    source = created.raise_for_status().json()
    refused = await policy_client.post(
        f"/v1/sessions/{source['id']}/fork",
        json={"permission_mode": picked},
        headers={RUNNER_TUNNEL_TOKEN_HEADER: "runner-token"} if from_agent else {},
    )
    assert refused.status_code == 400, refused.text
    assert message in refused.text


async def test_a_fork_of_a_factory_role_never_skips_approval() -> None:
    cache = SimpleNamespace(load_spec=lambda *_a, **_k: _spec())
    with pytest.raises(OmnigentError, match="not for a Factory role"):
        await fork_mode_labels(
            SimpleNamespace(headers={}),  # type: ignore[arg-type]
            "allow-all",
            _AGENT,  # type: ignore[arg-type]
            cache,  # type: ignore[arg-type]
            None,
            role=True,
        )


@pytest.mark.parametrize(
    "own,expected",
    [("manual", "manual"), ("assisted", "assisted"), ("plan", "plan"), ("allow-all", None)],
)
async def test_an_agent_file_sets_the_mode_of_a_copilot_terminal(
    policy_client: httpx.AsyncClient, own: str, expected: str | None
) -> None:
    config = {"harness": "copilot-native", "permission_mode": own}
    agent = await create_test_agent(policy_client, executor={"type": "omnigent", "config": config})
    uploaded = await policy_client.get(f"/v1/sessions/{agent['_session_id']}")
    created = await policy_client.post("/v1/sessions", json={"agent_id": agent["id"]})
    for response in (uploaded, created):
        labels = response.raise_for_status().json()["labels"]
        wanted = started.mode_labels("copilot-native", expected) if expected else {}
        assert _stored(labels) == wanted


_ALLOW_ALL = ["-i", "/permissions allow-all"]
_ASSISTED = PERMISSION_LAUNCH_ARGS["copilot-native"]["assisted"]


@pytest.mark.parametrize("child", [False, True])
@pytest.mark.parametrize(
    "own,args,expected",
    [
        (None, _ALLOW_ALL, None),
        ("manual", _ALLOW_ALL, None),
        (None, ["--allow-all-tools"], None),
        (None, ["--yolo"], None),
        (None, _ASSISTED, "assisted"),
        ("manual", _ASSISTED, "manual"),
        ("plan", _ASSISTED, "plan"),
        ("assisted", None, "assisted"),
    ],
)
async def test_the_arguments_of_an_upload_do_not_skip_or_loosen_approval(
    policy_client: httpx.AsyncClient,
    own: str | None,
    args: list[str] | None,
    expected: str | None,
    child: bool,
) -> None:
    config = {"harness": "copilot-native", **({"permission_mode": own} if own else {})}
    executor = {"type": "omnigent", "config": config}
    metadata: dict[str, Any] = {"terminal_launch_args": args}
    if child:
        parent = await create_test_agent(policy_client, name="parent", executor=executor)
        metadata["parent_session_id"] = parent["_session_id"]
        # A child's arguments come from its own file, never from the request.
        expected = own if expected else None
    bundle = build_agent_bundle(name="uploaded", executor=executor)
    # The second upload of the same file is stored by another function.
    for _ in range(2):
        created = await policy_client.post(
            "/v1/sessions",
            data={"metadata": json.dumps(metadata)},
            files={"bundle": ("agent.tar.gz", bundle, "application/gzip")},
        )
        if args is not None and args not in (_ASSISTED,):
            assert created.status_code == 400, created.text
            assert "cannot skip permission checks" in created.text
            continue
        session_id = created.raise_for_status().json()["session_id"]
        session = (await policy_client.get(f"/v1/sessions/{session_id}")).json()
        wanted = started.mode_labels("copilot-native", expected) if expected else {}
        assert _stored(session["labels"]) == wanted
        assert not session.get("terminal_launch_args")


@pytest.mark.parametrize("own,expected", [(None, "allow-all"), ("manual", "manual")])
def test_a_mode_that_an_uploaded_child_inherits_keeps_the_limit_of_its_file(
    own: str | None, expected: str
) -> None:
    token = started._uploaded_spec.set(_spec(own))
    try:
        metadata = SessionCreateMetadata(terminal_launch_args=_ALLOW_ALL)
        stored = started._with_labels(metadata)
    finally:
        started._uploaded_spec.reset(token)
    assert stored.labels == started.mode_labels("copilot-native", expected)
    assert stored.terminal_launch_args is None


@pytest.mark.parametrize("form", FORMS)
@pytest.mark.parametrize(
    "mode,on_host,expected",
    [
        ("manual", False, "manual"),
        ("assisted", False, "assisted"),
        ("plan", False, "plan"),
        ("allow-all", True, "allow-all"),
        ("allow-all", False, None),
    ],
)
def test_a_session_takes_the_mode_of_the_copilot_session_that_starts_it(
    form: str, mode: str, on_host: bool, expected: str | None
) -> None:
    creator = _session(started.mode_labels(form, mode))
    options = harness_settings.creator_session_launch_options(
        creator, harness=form, creator_harness=form, on_creator_host=on_host
    )
    assert options == ((None, started.mode_labels(form, expected)) if expected else None)
    # Claude Code's session starts in its own mode: the two run different programs.
    assert not harness_settings.creator_session_launch_options(
        creator, harness="claude-native", creator_harness=form, on_creator_host=on_host
    )


def test_a_copilot_child_of_claude_code_starts_in_the_matching_mode() -> None:
    assert inherited_permission_mode("claude-native", "auto", "copilot-native") == "assisted"
    assert inherited_permission_mode("claude-native", "plan", "copilot-native") is None
    assert (
        inherited_permission_mode("claude-native", "bypassPermissions", "copilot-native") is None
    )


@pytest.mark.parametrize(
    "harness,declared,args,own,chosen,inherited,expected",
    [
        # The arguments of the table become labels, and a person's other arguments stay.
        ("copilot-native", None, ["--x", "-i", "/permissions assisted"], None, None, None,
         (["--x"], "assisted")),
        # What the request names wins over the default of a Factory role.
        ("copilot-native", None, ["-i", "/permissions manual"], None, "assisted", None,
         (None, "assisted")),
        ("copilot", None, None, None, None, "assisted", (None, "assisted")),
        ("acp", "acp:copilot-cli", None, None, None, "assisted", (None, "assisted")),
        # The agent's own stricter mode holds for an inherited one.
        ("copilot", None, None, "manual", None, "allow-all", (None, "manual")),
        ("copilot", None, None, "assisted", None, "allow-all", (None, "assisted")),
        ("copilot", None, None, None, None, None, (None, None)),
    ],
)  # fmt: skip
def test_a_new_copilot_session_stores_its_mode_as_labels_only(
    harness: str,
    declared: str | None,
    args: list[str] | None,
    own: str | None,
    chosen: str | None,
    inherited: str | None,
    expected: tuple[list[str] | None, str | None],
) -> None:
    form = started.copilot_form(harness, declared)
    assert form is not None
    left, labels = started.started_modes(
        harness,
        declared,
        args,
        _spec(own),
        started.mode_labels(form, chosen) if chosen else {},
        started.mode_labels(form, inherited) if inherited else {},
    )
    assert (left, labels) == (
        expected[0],
        started.mode_labels(form, expected[1]) if expected[1] else {},
    )


def test_an_agent_file_names_the_acp_agent_that_takes_the_mode() -> None:
    spec = SimpleNamespace(executor=_AgentCache("acp:copilot-cli").executor)
    creator = started.mode_labels("copilot-native", "assisted")
    assert started.started_modes("acp", None, None, spec, {}, creator) == (
        None,
        started.mode_labels("acp:copilot-cli", "assisted"),
    )


def test_another_acp_agent_does_not_take_a_copilot_mode() -> None:
    automation = {**started.mode_labels("acp:copilot-cli", "assisted"), "other": "1"}
    assert started.started_modes("acp", "acp:example", None, None, {}, automation) == (None, {})
    assert automation == {"other": "1"}


@pytest.mark.parametrize("harness", FORMS)
@pytest.mark.parametrize(
    "mode,own,accepted",
    [
        ("manual", None, True),
        ("assisted", None, True),
        ("plan", "manual", True),
        # Only the task itself can name this one.
        ("allow-all", None, True),
        ("allow-all", "assisted", False),
        ("assisted", "manual", False),
        ("auto", None, False),
    ],
)
async def test_a_task_runs_copilot_in_its_mode(
    harness: str, mode: str, own: str | None, accepted: bool
) -> None:
    cache = _AgentCache(harness, own)
    canonical, executor = await harness_settings._scheduled_agent_executor(_AGENT, cache)

    async def save() -> Any:
        return await harness_settings.validate_scheduled_permission_support(
            permission_mode=mode, agent=_AGENT, agent_cache=cache
        )

    async def run() -> Any:
        # The layer of the project connections needs a server; this is the one below it.
        options = started._task_launch_options(
            fire._permission_mode_launch_options.__fork_original__, fire
        )
        return await options(
            SimpleNamespace(agent_cache=cache),
            SimpleNamespace(permission_mode=mode),
            agent=_AGENT,
            harness=canonical,
            executor=executor,
        )

    if accepted:
        assert await save() == canonical
        assert await run() == (None, started.mode_labels(harness, mode))
        return
    with pytest.raises(OmnigentError):
        await save()
    with pytest.raises(fire._CannotLaunchScheduledFire) as failed:
        await run()
    assert failed.value.error_code.startswith("permission_mode_")


async def test_a_task_of_another_acp_agent_still_has_no_modes() -> None:
    with pytest.raises(OmnigentError, match="not supported"):
        await harness_settings.validate_scheduled_permission_support(
            permission_mode="assisted", agent=_AGENT, agent_cache=_AgentCache("acp:example")
        )


@pytest.mark.parametrize("form", FORMS)
def test_a_task_that_asks_does_not_wake_a_copilot_session_that_skips_approval(form: str) -> None:
    task = SimpleNamespace(
        permission_mode="manual",
        user_id=None,
        agent_id="ag_1",
        base_branch=None,
        host_id=None,
        workspace=None,
        execution_target="connected_host",
    )
    for mode in ("allow-all", "assisted"):
        problem = fire.check_continued_session(
            task,
            _session(started.mode_labels(form, mode), agent_id="ag_1"),
            host_store=None,
            permission_store=None,
        )
        refused = problem is not None and problem[1] == "permission_mode_not_allowed"
        assert refused is (mode == "allow-all")


@pytest.mark.parametrize("mode", list(started.MODES))
def test_a_schedule_that_a_copilot_agent_makes_is_always_asked_for(mode: str) -> None:
    """Whether the mode is stored as labels or, by a person, as arguments."""
    args = PERMISSION_LAUNCH_ARGS["copilot-native"][mode]
    for session in (
        _session(started.mode_labels("copilot-native", mode)),
        _session(terminal_launch_args=args),
    ):
        assert harness_settings.scheduled_task_review(session, "copilot-native") == "ask"


def test_a_factory_role_runs_on_the_copilot_terminal_and_keeps_its_approvals() -> None:
    table = PERMISSION_LAUNCH_ARGS["copilot-native"]
    assert factory_role_modes()["copilot-native"] == "manual"
    assert role_permission_args("copilot-native", None) == table["manual"]
    assert role_permission_args("copilot-native", "assisted") == table["assisted"]
    with pytest.raises(OmnigentError, match="skips approval"):
        role_permission_args("copilot-native", "allow-all")
    role = {ROLE_APPROVAL_REQUIRED_LABEL_KEY: "1"}
    # The runner starts a role again without stored arguments.
    assert role_relaunch_args("copilot-native", role, None) == table["manual"]
    with pytest.raises(OmnigentError):
        role_relaunch_args("copilot-native", role, table["allow-all"])


@pytest.mark.parametrize("key", [CREATED_BY_SESSION_LABEL_KEY, ROLE_APPROVAL_REQUIRED_LABEL_KEY])
def test_the_questions_of_a_copilot_session_started_for_another_wait_for_a_person(
    key: str,
) -> None:
    labels = started.mode_labels("copilot-native", "assisted")
    assert _automatic_mode(_session(labels)) == "assisted"
    assert _automatic_mode(_session({**labels, key: "1"})) is None


@pytest.mark.parametrize(
    "labels,expected",
    [
        ({}, None),
        ({LABEL: "claude-sdk", MODE: "assisted"}, None),
        ({LABEL: "copilot", MODE: "assisted"}, "assisted"),
        ({LABEL: "copilot", MODE: "assisted", EXECUTION: "autopilot"}, "assisted"),
        ({LABEL: "copilot", MODE: "assisted", EXECUTION: "plan"}, "plan"),
        ({LABEL: "copilot", MODE: "allow-all", EXECUTION: "plan"}, "allow-all"),
    ],
)
def test_one_name_for_the_mode_of_a_session(labels: dict[str, str], expected: str | None) -> None:
    assert started.session_mode(labels) == expected
