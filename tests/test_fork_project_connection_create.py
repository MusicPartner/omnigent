"""Project connections on child sessions, scheduled runs and runs copied from a session."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from omnigent._fork import project_connection_create
from omnigent.project_connections import (
    PROJECT_CONNECTION_LABEL_KEY,
    ProjectConnectionError,
    connection_for_new_session,
)
from omnigent.runner import tool_dispatch
from omnigent.server.feature_flags import resolve_feature_flags
from omnigent.server.scheduled import fire, source_session

CID = "c" * 32
CODEX_PROJECT = {"connections": {"codex": {"source": "managed", "connection_id": CID}}}
CLAUDE_PROJECT = {"connections": {"claude": {"source": "managed", "connection_id": CID}}}
ROUTING = {
    "omnigent.project_connection": "codex+isolated",
    "omnigent.managed_connection": CID,
}
NOTE = "omnigent.project_connection_note"


def _host_project(*, enforce: bool) -> dict[str, Any]:
    """A project saved before a connection had to be managed."""
    return {"connections": {"codex": {"codex_profile": "team-a", "enforce": enforce}}}


class _Projects:
    def __init__(self, configs: dict[str, dict[str, Any]]) -> None:
        self._configs = configs

    def get(self, project_id: str, *, user_id: str | None) -> SimpleNamespace | None:
        config = self._configs.get(project_id)
        return SimpleNamespace(config=config) if config and user_id == "owner" else None


def _resolve(**overrides: Any) -> dict[str, str]:
    inputs: dict[str, Any] = {
        "enabled": True,
        "required": False,
        "project_store": _Projects({"p": CODEX_PROJECT}),
        "project_id": None,
        "parent_project_id": None,
        "is_child": False,
        "user_id": "owner",
        "harness": "codex-native",
        "executor_auth": None,
        "launch_args": None,
    }
    return connection_for_new_session(**{**inputs, **overrides})


def test_child_without_a_project_uses_its_parents_project() -> None:
    assert _resolve(is_child=True, parent_project_id="p") == ROUTING
    # A top-level session never borrows a parent project.
    assert _resolve(parent_project_id="p") == {}


@pytest.mark.parametrize("harness", ["copilot-native", "native-copilot", "github-copilot-native"])
@pytest.mark.parametrize("executor_auth", [None, object()], ids=["no-auth", "agent-auth"])
@pytest.mark.parametrize("enforce", [True, False])
def test_native_copilot_is_routed_by_its_own_or_its_parents_project(
    harness: str, executor_auth: object | None, enforce: bool
) -> None:
    binding = {"source": "managed", "connection_id": CID, "enforce": enforce}
    projects = _Projects({"p": {"connections": {"copilot": binding}}})
    # Its launch never applies the agent's own credential, so that does not outrank the project.
    inputs = {"project_store": projects, "harness": harness, "executor_auth": executor_auth}
    routing = {**ROUTING, PROJECT_CONNECTION_LABEL_KEY: "copilot+isolated"}
    assert _resolve(**inputs, project_id="p") == routing
    assert _resolve(**inputs, is_child=True, parent_project_id="p") == routing


@pytest.mark.parametrize(
    ("overrides", "noted"),
    [
        ({"harness": "codex-native"}, True),
        ({"harness": "codex"}, True),
        ({"is_child": True, "project_id": None, "parent_project_id": "p"}, True),
        # Another family, the agent's own credential, and the feature off say nothing.
        ({"harness": "claude-native"}, False),
        ({"executor_auth": object()}, False),
        ({"enabled": False}, False),
    ],
)
def test_a_session_beside_an_optional_host_binding_says_why_it_has_no_connection(
    overrides: dict[str, Any], noted: bool
) -> None:
    projects = _Projects({"p": _host_project(enforce=False)})
    inputs = {"project_store": projects, "project_id": "p", "launch_args": ["-x"], **overrides}
    labels = _resolve(**inputs)
    assert labels.keys() == ({NOTE} if noted else set())
    if noted:
        assert "uses the sign-in of its host" in labels[NOTE]
        assert "choose one in the project's settings" in labels[NOTE]


def test_required_project_refuses_only_top_level_sessions_while_on() -> None:
    with pytest.raises(ProjectConnectionError, match="requires a project"):
        _resolve(required=True)
    assert _resolve(required=True, is_child=True) == {}
    assert _resolve(enabled=False, required=True) == {}


def _fire_deps(features: str, *, project_required: bool = False) -> SimpleNamespace:
    return SimpleNamespace(
        app_state=SimpleNamespace(
            feature_flags=resolve_feature_flags({"OMNIGENT_FEATURES": features}),
            project_required=project_required,
        ),
        project_store=_Projects({"p": CODEX_PROJECT, "c": CLAUDE_PROJECT}),
        single_user_owner=None,
    )


def _fire_agent(harness: str = "codex-native") -> dict[str, Any]:
    """What the fire path resolved about the task's agent."""
    executor = SimpleNamespace(config={"harness": harness}, type="omnigent", auth=None)
    return {"agent": None, "harness": harness, "executor": executor, "source": None}


async def _no_permission_mode(
    _deps: Any, _task: Any, **_agent: Any
) -> tuple[list[str] | None, dict[str, str]]:
    return None, {"omnigent.permission": "kept"}


async def test_scheduled_run_follows_the_project_connection() -> None:
    launch_options = project_connection_create.wrap_scheduled_launch_options(
        _no_permission_mode, fire
    )
    task = SimpleNamespace(
        id="t", agent_id="ag", user_id="owner", project_id="p", permission_mode=None
    )

    args, labels = await launch_options(_fire_deps("project_connections"), task, **_fire_agent())
    assert (args, labels) == (None, {"omnigent.permission": "kept", **ROUTING})
    # Off: upstream's answer, untouched.
    assert await launch_options(_fire_deps(""), task, **_fire_agent()) == (
        None,
        {"omnigent.permission": "kept"},
    )


async def test_scheduled_claude_run_keeps_only_its_mode_beside_a_connection() -> None:
    launch_options = project_connection_create.wrap_scheduled_launch_options(
        fire._permission_mode_launch_options.__wrapped__, fire
    )
    task = SimpleNamespace(
        id="t", agent_id="ag", user_id="owner", project_id="c", permission_mode="acceptEdits"
    )
    args, labels = await launch_options(
        _fire_deps("project_connections"), task, **_fire_agent("claude-native")
    )
    # The fire path records the mode only from exactly these arguments.
    assert args == ["--permission-mode", "acceptEdits"]
    assert labels["omnigent.managed_connection"] == CID


async def test_scheduled_run_without_a_required_project_fails_the_fire() -> None:
    launch_options = project_connection_create.wrap_scheduled_launch_options(
        _no_permission_mode, fire
    )
    task = SimpleNamespace(
        id="t", agent_id="ag", user_id="owner", project_id=None, permission_mode=None
    )
    with pytest.raises(fire._CannotLaunchScheduledFire) as raised:
        await launch_options(
            _fire_deps("project_connections", project_required=True), task, **_fire_agent()
        )
    assert raised.value.error_code == "project_connection_refused"


@pytest.mark.parametrize(
    ("project_id", "project_required", "starts"),
    [("p", False, False), (None, True, False), (None, False, True)],
    ids=["project", "project-required", "nothing-can-enforce"],
)
async def test_scheduled_run_fails_when_it_cannot_be_told_whether_it_needs_a_connection(
    project_id: str | None, project_required: bool, starts: bool
) -> None:
    """The run would otherwise start without the connection its project may enforce."""
    launch_options = project_connection_create.wrap_scheduled_launch_options(
        _no_permission_mode, fire
    )
    task = SimpleNamespace(
        id="t", agent_id="ag", user_id="owner", project_id=project_id, permission_mode=None
    )
    deps = _fire_deps("project_connections", project_required=project_required)
    deps.app_state.feature_flags = SimpleNamespace(enabled=lambda _feature: 1 / 0)
    if starts:
        options = await launch_options(deps, task, **_fire_agent())
        assert options == (None, {"omnigent.permission": "kept"})
        return
    with pytest.raises(fire._CannotLaunchScheduledFire, match="Run the task again") as raised:
        await launch_options(deps, task, **_fire_agent())
    assert raised.value.error_code == "project_connection_refused"


_CREATE = {
    "name": "n",
    "prompt": "Review.",
    "permission_mode": None,
    "rrule": "FREQ=DAILY",
    "agent_id": "ag",
}
_FILED = {"/v1/sessions/conv": {"project_id": "p"}}
_AS_CHILD = {
    "/v1/sessions/conv": {"parent_session_id": "conv_parent"},
    "/v1/sessions/conv_parent": {"project_id": "p"},
}
_CODEX = CODEX_PROJECT["connections"]["codex"]
_OPTIONAL = {"config": {"connections": {"codex": {**_CODEX, "enforce": False}}}}
_NOT_REQUIRED = {**_FILED, "/v1/projects/p": _OPTIONAL}
_REQUIRES = 'requires a model connection. Try again with project_id "p".'
_TASK_ID = "0123456789abcdef0123456789abcdef"
_SERVER = {
    "/v1/info": {
        "scheduled_task_projects": True,
        "scheduled_task_session_modes": True,
        "features": {"project_connections": True},
    },
    "/v1/agents/ag": {"harness": "codex-native"},
    "/v1/agents/ag_claude": {"harness": "claude-native"},
    "/v1/projects": {
        "data": [
            {"id": "default", "name": "Omnigent Automation"},
            {"id": "same", "name": "Same connection"},
            {"id": "other", "name": "No connection"},
        ]
    },
    "/v1/projects/p": {"config": CODEX_PROJECT},
    "/v1/projects/default": {"config": {}},
    "/v1/projects/same": {"config": CODEX_PROJECT},
    "/v1/projects/other": {"config": {}},
    "/v1/projects/optional": _OPTIONAL,
    "/v1/projects/another": {
        "config": {"connections": {"codex": {**_CODEX, "connection_id": "d" * 32}}}
    },
    "/v1/projects/shared": {"config": CODEX_PROJECT, "shared": True},
    "/v1/projects/gone": 404,
    "/v1/sessions/conv_peer": {"project_id": "p"},
    "/v1/sessions/conv_other": {"project_id": "other"},
}


async def _agent_writes(
    tool_name: str, args: dict[str, Any], answers: dict[str, Any], **options: Any
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """What the tool told the agent of session ``conv``, and what reached the server."""
    bodies = {**_SERVER, **answers}
    written: list[dict[str, Any]] = []

    def answer(request: httpx.Request) -> httpx.Response:
        if request.method != "GET":
            assert request.url.path.startswith("/v1/scheduled-tasks")
            written.append(json.loads(request.content))
            return httpx.Response(200, json={"id": _TASK_ID})
        body = bodies[request.url.path]
        return httpx.Response(body) if isinstance(body, int) else httpx.Response(200, json=body)

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(answer), base_url="http://server.example.com"
    ) as client:
        output = await tool_dispatch._execute_scheduled_task_tool(
            tool_name,
            json.dumps(args),
            server_client=client,
            conversation_id="conv",
            **options,
        )
    return json.loads(output), written


_CONTINUES = {"session_mode": "continue", "session_id": "conv"}


@pytest.mark.parametrize(
    ("answers", "named", "outcome"),
    [
        pytest.param(_FILED, {}, _REQUIRES, id="required"),
        pytest.param(_AS_CHILD, {}, _REQUIRES, id="sub-agent"),
        # Which connection it needs is unknown, so the project decides at each run.
        pytest.param({**_FILED, "/v1/agents/ag": 404}, {}, _REQUIRES, id="unknown-agent"),
        pytest.param(
            {**_FILED, "/v1/agents/ag": {"harness": "acp"}}, {}, _REQUIRES, id="unknown-acp-agent"
        ),
        pytest.param(
            {**_FILED, "/v1/projects/p": 500}, {}, "could not check", id="unread-project"
        ),
        pytest.param(_NOT_REQUIRED, {}, "default", id="not-required"),
        pytest.param(_FILED, {"agent_id": "ag_claude"}, "default", id="another-harness"),
        pytest.param(
            {**_FILED, "/v1/info": {"scheduled_task_projects": True}},
            {},
            "default",
            id="feature-off",
        ),
        pytest.param({"/v1/sessions/conv": {}}, {}, "default", id="session-without-project"),
        pytest.param(_FILED, {"project_id": None}, _REQUIRES, id="opts-out"),
        pytest.param(_AS_CHILD, {"project_id": None}, _REQUIRES, id="sub-agent-opts-out"),
        pytest.param(_NOT_REQUIRED, {"project_id": None}, None, id="opts-out-not-required"),
        pytest.param(_FILED, {"project_id": "p"}, "p", id="names-the-project"),
        pytest.param(_AS_CHILD, {"project_id": "p"}, "p", id="sub-agent-names-the-project"),
        pytest.param(_FILED, {"project_id": "same"}, "same", id="same-connection"),
        pytest.param(_FILED, {"project_name": "Same connection"}, "same", id="same-by-name"),
        pytest.param(_FILED, {"project_id": "other"}, _REQUIRES, id="no-connection"),
        pytest.param(_FILED, {"project_name": "No connection"}, _REQUIRES, id="none-by-name"),
        # The tool would create it, without a connection.
        pytest.param(_FILED, {"project_name": "New"}, _REQUIRES, id="new-project"),
        pytest.param(_FILED, {"project_id": "another"}, _REQUIRES, id="another-connection"),
        pytest.param(_FILED, {"project_id": "optional"}, _REQUIRES, id="same-but-optional"),
        pytest.param(_FILED, {"project_id": "shared"}, _REQUIRES, id="another-persons-project"),
        pytest.param(_FILED, {"project_id": "gone"}, _REQUIRES, id="unknown-project"),
        # Without a project, a run after the session is deleted starts a new one in none.
        pytest.param(_FILED, _CONTINUES, _REQUIRES, id="continues-in-no-project"),
        pytest.param(_FILED, {**_CONTINUES, "project_id": "p"}, "p", id="continues"),
        pytest.param(
            _FILED,
            {**_CONTINUES, "session_id": "conv_other", "project_id": "p"},
            _REQUIRES,
            id="continues-a-session-elsewhere",
        ),
    ],
)
async def test_an_agent_creates_automations_only_on_the_connection_its_project_requires(
    answers: dict[str, Any], named: dict[str, str | None], outcome: str | None
) -> None:
    told, written = await _agent_writes("sys_scheduled_task_create", {**_CREATE, **named}, answers)
    if outcome and " " in outcome:
        assert outcome in told["error"]
        assert written == []
    else:
        assert [task.get("project_id") for task in written] == [outcome]


_TASK = {
    "agent_id": "ag",
    "project_id": "p",
    "session_mode": "new",
    "session_id": None,
    "prompt": "Review.",
    "permission_mode": None,
}
_OUTSIDE = {"project_id": None}


@pytest.mark.parametrize("guarded", [False, True])
@pytest.mark.parametrize(
    ("answers", "stored", "change", "refusal"),
    [
        pytest.param(_FILED, {}, {"state": "active"}, None, id="stays"),
        pytest.param(_FILED, {}, {"project_id": None}, _REQUIRES, id="leaves-the-project"),
        pytest.param(_AS_CHILD, {}, {"project_id": None}, _REQUIRES, id="sub-agent-leaves"),
        pytest.param(_FILED, {}, {"project_id": "other"}, _REQUIRES, id="moves"),
        pytest.param(_FILED, {}, {"project_name": "New"}, _REQUIRES, id="moves-to-a-new-project"),
        pytest.param(_FILED, {}, {"project_id": "same"}, None, id="moves-to-the-same-connection"),
        pytest.param(
            _FILED,
            {**_CONTINUES, "project_id": None},
            {"session_mode": "new"},
            _REQUIRES,
            id="stops-continuing",
        ),
        pytest.param(
            _FILED, {}, {**_CONTINUES, "session_id": "conv_peer"}, None, id="continues-a-peer"
        ),
        pytest.param(
            _FILED,
            {},
            {**_CONTINUES, "session_id": "conv_other"},
            _REQUIRES,
            id="continues-a-session-elsewhere",
        ),
        pytest.param(
            _FILED,
            {"agent_id": "ag_claude", "project_id": "default"},
            {"agent_id": "ag"},
            _REQUIRES,
            id="switches-the-agent",
        ),
        pytest.param(
            _FILED,
            {"agent_id": "ag_claude", "project_id": "default"},
            {"agent_id": "ag", "project_id": "p"},
            None,
            id="switches-the-agent-and-comes-back",
        ),
        pytest.param(
            _FILED,
            {"agent_id": "ag_claude", "project_id": "default"},
            {"state": "active"},
            None,
            id="another-harness",
        ),
        # Neither starts a run, so a person's own automation elsewhere stays where it is.
        pytest.param(_FILED, _OUTSIDE, {"state": "paused"}, None, id="pauses-outside"),
        pytest.param(_FILED, _OUTSIDE, {"name": "x"}, None, id="renames-outside"),
        pytest.param(_FILED, _OUTSIDE, {"reasoning_effort": "low"}, None, id="effort-outside"),
        pytest.param(
            _FILED,
            _OUTSIDE,
            {"reasoning_effort": "low", "state": "active"},
            _REQUIRES,
            id="resumes-outside-with-an-effort",
        ),
        pytest.param(
            _FILED,
            _OUTSIDE,
            {"state": "paused", "prompt": "Other work."},
            _REQUIRES,
            id="pauses-outside-with-a-new-prompt",
        ),
        pytest.param(
            _FILED,
            _OUTSIDE,
            {"name": "x", "permission_mode": "acceptEdits"},
            _REQUIRES,
            id="renames-outside-with-a-new-mode",
        ),
        pytest.param(_FILED, _OUTSIDE, {"state": "active"}, _REQUIRES, id="resumes-outside"),
        pytest.param(_NOT_REQUIRED, {}, {"project_id": None}, None, id="not-required"),
        pytest.param(
            {**_FILED, f"/v1/scheduled-tasks/{_TASK_ID}": 500},
            {},
            {"state": "active"},
            "could not check",
            id="unread-task",
        ),
    ],
)
async def test_an_agent_changes_automations_only_on_the_connection_its_project_requires(
    answers: dict[str, Any],
    stored: dict[str, Any],
    change: dict[str, Any],
    refusal: str | None,
    guarded: bool,
) -> None:
    # A change that no person sees carries only what changes.
    review = {} if guarded else {"prompt": "Review.", "permission_mode": None}
    told, written = await _agent_writes(
        "sys_scheduled_task_update",
        {"scheduled_task_id": _TASK_ID, **review, **change},
        {f"/v1/scheduled-tasks/{_TASK_ID}": {**_TASK, **stored}, **answers},
        guarded_task_change=guarded,
    )
    if refusal:
        assert refusal in told["error"]
        assert written == []
    else:
        assert "error" not in told
        assert len(written) == 1


def test_run_copied_from_a_session_drops_the_sources_routing_labels() -> None:
    dropped = project_connection_create.wrap_run_copy_dropped_label_keys(
        source_session.run_copy_dropped_label_keys, fire
    )
    keys = dropped({"omnigent.project_connection": "codex"}, agent_changed=False)
    assert {
        "omnigent.project_connection",
        "omnigent.managed_connection",
        "omnigent.project_connection_note",
    } <= keys


def test_stored_bundle_is_deleted_when_the_connection_refuses() -> None:
    deleted: list[str] = []
    module = SimpleNamespace(
        _delete_stored_session_bundle_after_failure=lambda _store, location: deleted.append(
            location
        )
    )

    def never_called(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("persisted despite the refusal")

    persist = project_connection_create.wrap_persist_stored_bundle(never_called, module)
    token = project_connection_create._UPLOAD_CONNECTION.set(
        project_connection_create.UploadConnection(
            app_state=SimpleNamespace(project_store=_Projects({"p": _host_project(enforce=True)})),
            user_id="owner",
            project_id="p",
            parent_project_id=None,
            is_child=False,
            harness="codex",
            executor_auth=None,
        )
    )
    try:
        metadata = SimpleNamespace(terminal_launch_args=None, labels={})
        with pytest.raises(ProjectConnectionError, match="so the session can't start"):
            persist("conversations", "artifacts", metadata, agent_bundle_location="ag/b")
    finally:
        project_connection_create._UPLOAD_CONNECTION.reset(token)
    assert deleted == ["ag/b"]
