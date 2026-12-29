"""A native Claude or Codex start in a project that enforces a connection.

A session is checked against its project when it is created. Enforcing can be switched on
later, and a session's launch arguments can be replaced at any time, so every terminal
start is checked again: a session without the connection would run on the host's own login,
and some arguments leave the connection.

The server names the families the project enforces in the init envelope. A start without an
envelope reads the session, and only then its project. Native Copilot has no envelope and
shares this check. What an answer means is the same for every start and for a turn:

- Only a project of the session's own user can enforce, as at creation. One that is shared
  with the user enforces nothing for them.
- "Not found" can also mean "not yours", so the last known rule stays. Where none is known,
  nothing is enforced. Deleting a project takes its sessions out, which ends the rule.
- Without an answer the last known rule stays. Where none is known, a start that could leave
  a connection is refused.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import functools
import json
import logging
import urllib.parse
from collections.abc import Mapping, Sequence
from contextvars import ContextVar
from typing import Any

import httpx

from omnigent._fork.project_connection_launch import is_routed, server_enabled
from omnigent._fork.project_connection_runner import server_may_have_connections
from omnigent._fork.project_connections_topic import rule_of_turn
from omnigent.entities.scheduled_task import (
    DEFAULT_AUTOMATION_PROJECT_NAME,
    create_uses_default_automation_project,
)
from omnigent.gateway_models import FAMILY_LABELS
from omnigent.project_connections import (
    ENFORCED_FAMILIES_LABEL_KEY,
    ENFORCED_FAMILIES_UNREAD,
    ProjectConnection,
    ProjectConnectionError,
    agent_login_refused,
    connection_owner,
    connections_from_config,
    harness_family,
    is_routed_for,
    refuse_launch_arguments,
    refused_launch_argument,
    session_project_id,
    takes_no_connection,
    without_enforced_connection,
)
from omnigent.util.http_retry import transient_failure, wait_out_rate_limits

_logger = logging.getLogger(__name__)
_READ_TIMEOUT_S = 10.0


@dataclasses.dataclass
class _Start:
    """A native start, for the loader that reads its session."""

    family: str
    #: Whether the agent has its own ``executor.auth``, which an enforced connection refuses.
    own_login: bool = False
    #: What a Claude start without an envelope read, and checked, before it changed anything.
    claude_metadata: Any = None


#: The native start in progress.
starting: ContextVar[_Start | None] = ContextVar("project_connection_starting", default=None)
#: Whether the project enforced the family when a start of the session last found out.
_last_known: dict[tuple[str, str], bool] = {}

# The server's project and session stores, while the feature is on.
_stores: tuple[Any, Any] | None = None


def configure_stores(project_store: Any, session_store: Any) -> None:
    """Record where this server process reads a session's project."""
    global _stores
    _stores = (project_store, session_store) if project_store and session_store else None


def _enforced_families(conversation: Any, project_store: Any, session_store: Any) -> str:
    """The label's value for *conversation*: its project's enforced families, comma-separated."""
    try:
        project_id = session_project_id(session_store, conversation)
        owner = connection_owner(session_store, conversation)
        project = project_store.get(project_id, user_id=owner) if project_id else None
        return _label_value(project.config if project is not None else {})
    except Exception:  # any store failure; the start then follows what the runner last knew
        _logger.warning("could not read the project of a starting session", exc_info=True)
        return ENFORCED_FAMILIES_UNREAD


def _label_value(config: dict[str, Any]) -> str:
    enforced = connections_from_config(config).items()
    return ",".join(family for family, found in enforced if found.enforce)


def wrap_session_init_payload_with_window(original: Any, _module: Any) -> Any:
    """Name the enforced families in the envelope of a session that has a project."""
    from omnigent.runner.session_init_protocol import SESSION_INIT_PAYLOAD_KEY

    @functools.wraps(original)
    async def build(
        payload: dict[str, object], conversation: Any, *, store_slots: Any = None
    ) -> dict[str, object]:
        body: dict[str, object] = await original(payload, conversation, store_slots=store_slots)
        envelope = body.get(SESSION_INIT_PAYLOAD_KEY)
        filed = conversation.project_id or conversation.parent_conversation_id
        if not server_enabled() or _stores is None or not filed or not isinstance(envelope, dict):
            return body
        async with store_slots or contextlib.nullcontext():
            families = await asyncio.to_thread(_enforced_families, conversation, *_stores)
        snapshot = envelope["snapshot"]
        labels = {**snapshot["labels"], ENFORCED_FAMILIES_LABEL_KEY: families}
        return {
            **body,
            SESSION_INIT_PAYLOAD_KEY: {**envelope, "snapshot": {**snapshot, "labels": labels}},
        }

    return build


async def _rule_for_turn(conversation: Any) -> dict[str, str]:
    """What the project of *conversation* enforces now, for the runner's next turn.

    While the feature is on it always answers, so a client cannot put an answer of its own
    into the message. Reads the stores only for a session that is in a project and has no
    connection.
    """
    if not server_enabled() or _stores is None:
        return {}
    if not (conversation.project_id or conversation.parent_conversation_id):
        families = ""
    elif is_routed(conversation.labels):
        families = ENFORCED_FAMILIES_UNREAD  # nothing to tell: it follows its connection
    else:
        families = await asyncio.to_thread(_enforced_families, conversation, *_stores)
    return {ENFORCED_FAMILIES_LABEL_KEY: families}


def wrap_message_to_runner(original: Any, _module: Any) -> Any:
    """Tell the runner with each message what the session's project enforces."""

    @functools.wraps(original)
    async def forward(session_id: str, conv: Any, *args: Any, **kwargs: Any) -> Any:
        token = rule_of_turn.set(await _rule_for_turn(conv))
        try:
            return await original(session_id, conv, *args, **kwargs)
        finally:
            rule_of_turn.reset(token)

    return forward


def unread_project(family: str | None = None) -> ProjectConnectionError:
    """The refusal of a start that could not find out whether the project enforces."""
    which = f"{FAMILY_LABELS[family]} connection" if family else "connections"
    return _not_started(f"check the project's {which}")


def _not_started(could_not: str) -> ProjectConnectionError:
    return ProjectConnectionError(
        f"The session was not started: Omnigent could not {could_not}. Check that the host can "
        "reach the server, then start the session again."
    )


def refuse_enforced_start(family: str, launch_args: Sequence[str], *, routed: bool) -> None:
    """Refuse a start that would leave the connection its project enforces.

    :param launch_args: What a person or agent supplied, without Omnigent's own arguments.
    :param routed: Whether the session uses a managed connection of *family*.
    :raises ProjectConnectionError: For a session without the connection, or with an
        argument that leaves it.
    """
    if not routed:
        raise without_enforced_connection(family)
    refuse_launch_arguments(family, launch_args)


async def _project_enforces(
    family: str, session: Mapping[str, Any], server_client: httpx.AsyncClient, known: bool | None
) -> bool | None:
    """Whether the project of *session* enforces *family*; ``None`` when it cannot be read.

    :param known: What the runner last knew, for a project that is not found.
    """
    if not await server_may_have_connections(server_client):
        return False
    try:
        _, config = await _filed_project(server_client, session)
        binding = connections_from_config(config).get(family)
    except _NotFound:
        return bool(known)
    except (httpx.HTTPError, ValueError, ProjectConnectionError) as exc:
        _logger.info("could not read the session's project: %s", type(exc).__name__)
        return None
    return binding is not None and binding.enforce


async def read_enforced_families(
    session: Mapping[str, Any], server_client: httpx.AsyncClient
) -> str | None:
    """The label's value for a session that a turn reads, as an init would bring it.

    ``None`` when the project is not found.
    """
    try:
        _, config = await _filed_project(server_client, session)
        return _label_value(config)
    except _NotFound:
        return None
    except (httpx.HTTPError, ValueError, ProjectConnectionError) as exc:
        _logger.info("could not read the session's project: %s", type(exc).__name__)
        return ENFORCED_FAMILIES_UNREAD


async def refused_automation(
    tool_name: str,
    arguments: str,
    session_id: str,
    server_client: httpx.AsyncClient,
    *,
    guarded: bool,
) -> str | None:
    """Why the automation that an agent's create or update would leave is refused, if so.

    Where the project of *session_id* requires a connection for the automation's harness, its
    runs stay on that one: in this project, or in one that requires the same connection.

    :param guarded: Whether the call changes an automation without a person's approval, so it
        may leave out what a person would review.
    """
    args = _automation_arguments(tool_name, arguments, guarded)
    if args is None or _gives_no_work(args, {}):
        return None
    if not await server_may_have_connections(server_client):
        return None
    try:
        try:
            own_project, required = await _required_connections(
                server_client, {"parent_session_id": session_id}
            )
            if not required:
                return None
            task: dict[str, Any] = {}
            if task_id := args.get("scheduled_task_id"):
                task = await _read(server_client, "scheduled-tasks", task_id)
        except _NotFound:
            return None
        if task and _gives_no_work(args, task):
            return None
        harness = await _agent_harness(server_client, args.get("agent_id") or task.get("agent_id"))
        # An agent whose connection cannot be told here needs all of them.
        if harness is not None and not takes_no_connection(harness):
            family = harness_family(harness)
            required = {name: found for name, found in required.items() if name == family}
        for place in await _places_of_runs(server_client, args, task) if required else ():
            try:
                project_id, found = await _required_connections(server_client, place)
            except _NotFound:
                project_id, found = None, {}
            if project_id != own_project and not required.items() <= found.items():
                return (
                    "nothing was scheduled, because this session's project requires a model "
                    f'connection. Try again with project_id "{own_project}".'
                )
    except (httpx.HTTPError, ValueError, ProjectConnectionError) as exc:
        _logger.info("could not check an agent's automation: %s", type(exc).__name__)
        return (
            "nothing was scheduled, because Omnigent could not check whether this session's "
            "project requires a model connection. Try again."
        )
    return None


def _gives_no_work(args: Mapping[str, Any], task: Mapping[str, Any]) -> bool:
    """Whether an update only pauses or renames *task*, or sets its reasoning effort.

    A reviewed one repeats the task's prompt and mode.
    """
    repeated = args.keys() - {"scheduled_task_id", "name", "state", "reasoning_effort"}
    return (
        args.get("state", "paused") == "paused"
        and repeated <= {"prompt", "permission_mode"}
        and all(key in task and args[key] == task[key] for key in repeated)
    )


def _automation_arguments(tool_name: str, arguments: str, guarded: bool) -> dict[str, Any] | None:
    """The call's arguments; ``None`` for a call that the tool itself reports as wrong."""
    from omnigent.policies.builtins.safety import scheduled_task_review_error
    from omnigent.tools.builtins.scheduled_tasks import canonical_scheduled_task_id

    try:
        args = json.loads(arguments)
    except ValueError:
        return None
    if not isinstance(args, dict):
        return None
    creates = tool_name == "sys_scheduled_task_create"
    if scheduled_task_review_error(
        args,
        action="create" if creates else "update",
        require_complete=creates or not guarded,
    ):
        return None
    if "project_name" in args and (
        "project_id" in args or not isinstance(args["project_name"], str)
    ):
        return None
    if creates:
        args.pop("scheduled_task_id", None)
        if create_uses_default_automation_project(args):
            args["project_name"] = DEFAULT_AUTOMATION_PROJECT_NAME
        return args
    task_id = canonical_scheduled_task_id(args.get("scheduled_task_id"))
    return {**args, "scheduled_task_id": task_id} if task_id else None


async def _places_of_runs(
    server_client: httpx.AsyncClient, args: Mapping[str, Any], task: Mapping[str, Any]
) -> list[dict[str, Any]]:
    """Where the automation runs after *args* change *task*, as sessions would be filed.

    A continued session counts beside the project, which takes the runs once it is deleted.
    """
    from omnigent.runner.session_projects import _find_project

    result = {**task, **args}
    project_id = result.get("project_id")
    if "project_name" in args:
        project = await _find_project(server_client, args["project_name"].strip())
        project_id = project["id"] if project else None  # the tool would create it
    places = [{"project_id": project_id}]
    mode = args.get("session_mode") or task.get("session_mode")
    if mode == "continue" and result.get("session_id"):
        places.append({"parent_session_id": result["session_id"]})
    return places


async def _required_connections(
    server_client: httpx.AsyncClient, session: Mapping[str, Any]
) -> tuple[str | None, dict[str, ProjectConnection]]:
    """The project of *session*, and the connections it requires by family."""
    project_id, config = await _filed_project(server_client, session)
    connections = connections_from_config(config).items()
    return project_id, {family: found for family, found in connections if found.enforce}


async def _agent_harness(server_client: httpx.AsyncClient, agent_id: object) -> str | None:
    """The harness of an agent; ``None`` for one that belongs to a session."""
    try:
        return (await _read(server_client, "agents", agent_id)).get("harness")
    except _NotFound:
        return None


class _NotFound(ValueError):
    """The project, session or agent is gone, or not for the caller to see."""


async def _read(
    server_client: httpx.AsyncClient, kind: str, item_id: object, query: str = ""
) -> dict[str, Any]:
    """One object of the server, e.g. of *kind* ``"projects"``."""
    path = f"/v1/{kind}/{urllib.parse.quote(str(item_id), safe='')}{query}"

    async def get() -> httpx.Response:
        return await wait_out_rate_limits(
            lambda: server_client.get(path, timeout=_READ_TIMEOUT_S), budget_s=_READ_TIMEOUT_S
        )

    try:
        response: httpx.Response | None = await get()
    except httpx.TransportError as exc:
        if not transient_failure("GET", error=exc):
            raise
        response = None
    if response is None or transient_failure("GET", status=response.status_code):
        response = await get()  # one failed read must not refuse the start
    if response.status_code == 404:
        raise _NotFound(path)
    found = response.raise_for_status().json()
    if not isinstance(found, dict):
        raise ValueError(f"{path} did not answer with an object")
    return found


async def _filed_project(
    server_client: httpx.AsyncClient, session: Mapping[str, Any]
) -> tuple[str | None, dict[str, Any]]:
    """The id and config of the session's project; a sub-agent uses its parent's."""
    while not session.get("project_id") and session.get("parent_session_id"):
        parent = session["parent_session_id"]
        session = await _read(server_client, "sessions", parent, "?include_items=false")
    project_id = session.get("project_id")
    if not project_id:
        return None, {}
    project = await _read(server_client, "projects", project_id)
    if project.get("shared"):
        return project_id, {}  # somebody else's, so it enforces nothing for the caller
    config = project.get("config")
    if not isinstance(config, dict):
        raise ValueError("the project's config cannot be read")
    return project_id, config


def _agent_has_own_login() -> bool:
    start = starting.get()
    return start is not None and start.own_login


def _check(
    family: str, session_id: str, session: Mapping[str, Any], enforced: bool | None
) -> None:
    """Refuse the start of *session* when its project enforces *family*, or last did.

    :param enforced: ``None`` when the project could not be read.
    """
    if enforced is None:
        enforced = _last_known.get((session_id, family))
    else:
        _last_known[session_id, family] = enforced
    if enforced is False:
        return
    try:
        if _agent_has_own_login():
            raise agent_login_refused(family)
        refuse_enforced_start(
            family,
            session.get("terminal_launch_args") or [],
            routed=is_routed_for(family, session.get("labels") or {}),
        )
    except ProjectConnectionError:
        if enforced is None:
            raise unread_project(family) from None
        raise


def _remember_no_project(family: str, session_id: str, session: Mapping[str, Any]) -> None:
    """Nothing is enforced for *session*, so a later start goes on when it cannot be read.

    Not for a session that kept its connection: such a start would run without it.
    """
    if is_routed(session.get("labels")):
        _last_known.pop((session_id, family), None)
    else:
        _last_known[session_id, family] = False


async def check_session(
    family: str, session_id: str, session: Mapping[str, Any], server_client: httpx.AsyncClient
) -> None:
    """Check a native start of *family* against its session, as the server has it now.

    The project is read only for a session that could leave its connection.

    :raises ProjectConnectionError: When the start would leave an enforced connection.
    """
    if not (session.get("project_id") or session.get("parent_session_id")):
        _remember_no_project(family, session_id, session)
        return
    args = session.get("terminal_launch_args") or []
    routed = is_routed_for(family, session.get("labels") or {})
    stays = routed and not _agent_has_own_login()
    if stays and refused_launch_argument(family, args) is None:
        return
    known = _last_known.get((session_id, family))
    enforced = await _project_enforces(family, session, server_client, known)
    _check(family, session_id, session, enforced)


async def check_read_session(
    session_id: str, session: Mapping[str, Any] | None, server_client: Any
) -> None:
    """Check the native start in progress against the session a loader just read.

    Does nothing outside a native Claude or Codex start.

    :param session: The server's answer, or ``None`` when the session could not be read.
    :raises ProjectConnectionError: When the start would leave an enforced connection.
    """
    start = starting.get()
    if start is None:
        return
    if session is not None:
        await check_session(start.family, session_id, session, server_client)
    elif _last_known.get((session_id, start.family)) is not False:
        if await server_may_have_connections(server_client):
            raise _not_started("read it from the server")


def wrap_native_launch(family: str, original: Any, module: Any) -> Any:
    """Check each terminal start of *family*, on both ways a start learns its session."""

    @functools.wraps(original)
    async def launch(ctx: Any) -> Any:
        spec = getattr(ctx.agent_spec, "spec", ctx.agent_spec)
        start = _Start(family, spec is not None and spec.executor.auth is not None)
        token = starting.set(start)
        try:
            if ctx.session_init is not None:
                session = ctx.session_init.snapshot.model_dump()
                stamped = session["labels"].get(ENFORCED_FAMILIES_LABEL_KEY)
                if stamped is not None:
                    unread = stamped == ENFORCED_FAMILIES_UNREAD
                    enforced = None if unread else family in stamped.split(",")
                    _check(family, ctx.session_id, session, enforced)
                else:  # the session is in no project, or the server has the feature off
                    _remember_no_project(family, ctx.session_id, session)
            if family == "claude" and ctx.session_init is None and ctx.server_client is not None:
                # Upstream loads the session after it has reset the bridge; a refusal comes first.
                start.claude_metadata = await module._load_legacy_claude_launch_metadata(
                    ctx.server_client, ctx.session_id
                )
            return await original(ctx)
        finally:
            starting.reset(token)

    return launch
