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


async def test_scheduled_run_fails_when_the_feature_cannot_be_read() -> None:
    """The run would otherwise start without the connection its project may enforce."""
    launch_options = project_connection_create.wrap_scheduled_launch_options(
        _no_permission_mode, fire
    )
    task = SimpleNamespace(
        id="t", agent_id="ag", user_id="owner", project_id="p", permission_mode=None
    )
    deps = _fire_deps("project_connections")
    deps.app_state.feature_flags = SimpleNamespace(enabled=lambda _feature: 1 / 0)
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
_OPTIONAL = {"connections": {"codex": {**CODEX_PROJECT["connections"]["codex"], "enforce": False}}}
_REQUIRES = 'requires a model connection. Try again with project_id "p".'


@pytest.mark.parametrize(
    ("answers", "named", "outcome"),
    [
        (_FILED, {}, _REQUIRES),
        (_AS_CHILD, {}, _REQUIRES),
        # Which connection it needs is unknown, so the project decides at each run.
        ({**_FILED, "/v1/agents/ag": 404}, {}, _REQUIRES),
        ({**_FILED, "/v1/agents/ag": {"harness": "acp"}}, {}, _REQUIRES),
        ({**_FILED, "/v1/projects/p": 500}, {}, "could not check"),
        ({**_FILED, "/v1/projects/p": {"config": _OPTIONAL}}, {}, "default"),
        ({**_FILED, "/v1/agents/ag": {"harness": "claude-native"}}, {}, "default"),
        ({**_FILED, "/v1/info": {"scheduled_task_projects": True}}, {}, "default"),
        ({"/v1/sessions/conv": {}}, {}, "default"),
        (_FILED, {"project_id": None}, _REQUIRES),
        (_AS_CHILD, {"project_id": None}, _REQUIRES),
        ({**_FILED, "/v1/projects/p": {"config": _OPTIONAL}}, {"project_id": None}, None),
        (_FILED, {"project_id": "p"}, "p"),
        # The approval card shows the project that the agent names.
        (_FILED, {"project_id": "other"}, "other"),
    ],
    ids=[
        "required",
        "sub-agent",
        "unknown-agent",
        "unknown-acp-agent",
        "unread-project",
        "not-required",
        "another-harness",
        "feature-off",
        "session-without-project",
        "opts-out",
        "sub-agent-opts-out",
        "opts-out-not-required",
        "names-the-project",
        "names-another-project",
    ],
)
async def test_an_agents_automation_does_not_leave_the_connection_its_project_requires(
    answers: dict[str, Any], named: dict[str, str | None], outcome: str | None
) -> None:
    bodies = {
        "/v1/info": {"scheduled_task_projects": True, "features": {"project_connections": True}},
        "/v1/projects/p": {"config": CODEX_PROJECT},
        "/v1/projects": {"data": [{"id": "default", "name": "Omnigent Automation"}]},
        "/v1/agents/ag": {"harness": "codex-native"},
        **answers,
    }
    created: list[dict[str, Any]] = []

    def answer(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            assert request.url.path == "/v1/scheduled-tasks"
            created.append(json.loads(request.content))
            return httpx.Response(201, json={"id": "t"})
        body = bodies[request.url.path]
        return httpx.Response(body) if isinstance(body, int) else httpx.Response(200, json=body)

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(answer), base_url="http://server.example.com"
    ) as client:
        output = await tool_dispatch._execute_scheduled_task_tool(
            "sys_scheduled_task_create",
            json.dumps({**_CREATE, **named}),
            server_client=client,
            conversation_id="conv",
        )
    if outcome and " " in outcome:
        assert outcome in json.loads(output)["error"]
        assert created == []
    else:
        assert [task.get("project_id") for task in created] == [outcome]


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
