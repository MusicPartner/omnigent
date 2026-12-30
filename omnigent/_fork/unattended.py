"""Session-scoped automatic review and policy feedback."""

from __future__ import annotations

import contextlib
import contextvars
import dataclasses
import functools
import logging
import os
from collections.abc import Callable, Coroutine, Iterable, Iterator, Mapping
from typing import TYPE_CHECKING, Any

from omnigent._fork.copilot_modes import (
    EXECUTION,
    EXECUTION_ENV,
    EXECUTION_MODES,
    LABEL,
    MODE,
    PERMISSION_MODES,
)
from omnigent._fork.copilot_running_mode import (
    AUTOPILOT,
    RUNNING_MODES,
    SEEN_LABEL_KEYS,
    SEEN_MODE,
    SEEN_PERMISSION,
)
from omnigent._fork.copilot_started_modes import (
    FREEDOM,
    MODES,
    NO_SPEC_MODE,
    copilot_form,
    mode_labels,
    refuse_without_approvals,
    requested_labels,
)
from omnigent._fork.copilot_started_modes import (  # the session routes call it here
    started_modes as started_modes,
)
from omnigent._fork.patches import Patch, register
from omnigent.acp_builtin_agents import builtin_acp_harness
from omnigent.harness_entries import harness_entry
from omnigent.runtime.launch_contributions import (
    LaunchContribution,
    LaunchContributor,
    LaunchRequest,
    LaunchStage,
    register_launch_contributor,
)
from omnigent.runtime.tool_events import (
    AskDisposition,
    PolicyAsk,
    ask_disposition,
    register_ask_disposition,
)

if TYPE_CHECKING:
    import asyncio

    from fastapi import Request
    from starlette.requests import HTTPConnection

    from omnigent.entities import Agent, Conversation
    from omnigent.runner.routing import RunnerRouter
    from omnigent.runtime.agent_cache import AgentCache
    from omnigent.server.schemas import SessionCreateInput
    from omnigent.spec.types import AgentSpec
    from omnigent.stores.agent_store import AgentStore
    from omnigent.stores.conversation_store import ConversationStore
    from omnigent.stores.permission_store import PermissionStore

_logger = logging.getLogger(__name__)

# Each Copilot harness by its label, and the harness whose worker gets the modes in its
# environment; the launch of the terminal reads the labels itself.
COPILOT = {
    "copilot": "copilot",
    "acp:copilot-cli": "acp",
    "copilot-native": "",
}
# A person's choice: a session that something else starts takes over only manual review.
REVIEW_LABEL_KEYS = (LABEL, MODE, EXECUTION)
# Manual and assisted review for every picker; allow-all and execution modes are Copilot only.
REVIEW_MODES = ("manual", "assisted")
# The harnesses whose autopilot turns this permission mode on, whatever a person chose: the
# read-back would stop every turn of another mode.
_AUTOPILOT_PERMISSION = {"acp:copilot-cli": "allow-all"}


def _has_review_picker(harness: str) -> bool:
    return (
        harness in COPILOT
        or harness in ("claude-sdk", "codex")
        or (harness.startswith("acp:") and len(harness) > 4)
    )


def _picker_modes(harness: str) -> tuple[str, ...]:
    return PERMISSION_MODES if harness in COPILOT else REVIEW_MODES


def _declare_modes(
    original: Callable[[], list[dict[str, Any]]], _module: object
) -> Callable[[], list[dict[str, Any]]]:
    """Add the modes to each Copilot's capabilities.

    The terminal, and ACP without a local entry, have no row: theirs has no label, so that no
    picker offers it.
    """

    @functools.wraps(original)
    def harness_catalog() -> list[dict[str, Any]]:
        rows = original()
        for harness in COPILOT:
            row: dict[str, Any] | None = next((row for row in rows if row["id"] == harness), None)
            if row is None:
                row = {"id": harness}
                rows.append(row)
            row["capabilities"] = {
                **row.get("capabilities", {}),
                "permission_modes": list(PERMISSION_MODES),
                "execution_modes": list(EXECUTION_MODES),
            }
            if needed := _AUTOPILOT_PERMISSION.get(harness):
                row["capabilities"]["autopilot_permission_mode"] = needed
        return rows

    return harness_catalog


register(
    Patch(
        "omnigent.server.routes.harnesses",
        "harness_catalog",
        _declare_modes,
        "baaba55c39d0590f",
        "the web offers the Copilot modes where the server declares them",
    )
)


def review_env(labels: Mapping[str, str] | None, harness: str | None) -> dict[str, str]:
    """Forward the user's selection only to the intended harness."""
    if (
        labels
        and harness
        and COPILOT.get(labels.get(LABEL, "")) == harness
        and labels.get(MODE) in _picker_modes(labels[LABEL])
    ):
        return {
            f"HARNESS_{harness.upper()}_PERMISSION_MODE": labels[MODE],
            EXECUTION_ENV: labels.get(EXECUTION) or EXECUTION_MODES[0],
        }
    return {}


def _review_contribution(request: LaunchRequest) -> LaunchContribution | None:
    if request.harness not in COPILOT.values():
        return None
    env = review_env(request.labels, request.harness)
    if not env:
        # The worker inherits the host's environment. Blank reads as unset, so only the agent's
        # own permission mode, which the launch already set, applies to a session not enrolled.
        mode_key = f"HARNESS_{request.harness.upper()}_PERMISSION_MODE"
        env = {EXECUTION_ENV: "", mode_key: (request.env or {}).get(mode_key, "")}
    return LaunchContribution(env=env)


register_launch_contributor(
    LaunchContributor("review", 500, frozenset({LaunchStage.WORKER_START}), _review_contribution)
)


def review_labels(
    harness: str | None,
    raw_harness: str | None,
    mode: str | None,
    args: list[str] | None,
    labels: Mapping[str, str],
    execution_mode: str | None = None,
) -> dict[str, str]:
    """Keep the ACP slug and require explicit review selection outside native sessions."""
    from omnigent.errors import ErrorCode, OmnigentError

    if harness in ("claude-native", "codex-native"):
        return {LABEL: harness}
    if harness == "acp":
        harness = builtin_acp_harness(raw_harness) or raw_harness
    if harness in COPILOT:  # A person chooses Allow all with ``permission_mode``.
        refuse_without_approvals(harness, args, labels)
    if execution_mode is not None and (
        harness not in COPILOT or execution_mode not in EXECUTION_MODES
    ):
        raise OmnigentError(
            f"execution_mode must be one of {list(EXECUTION_MODES)} on a GitHub Copilot session",
            code=ErrorCode.INVALID_INPUT,
        )
    # An execution mode alone keeps Copilot's default review, applied and read back.
    mode = mode or (REVIEW_MODES[0] if execution_mode else None)
    needed = _AUTOPILOT_PERMISSION.get(harness or "", mode)
    if execution_mode == "autopilot" and mode != needed:
        raise OmnigentError(
            "Copilot ACP runs Autopilot only with the permission mode Allow all: choose Allow "
            "all, or the execution mode Agent or Plan.",
            code=ErrorCode.INVALID_INPUT,
        )
    if harness and _has_review_picker(harness) and mode in _picker_modes(harness):
        if args is not None:
            raise OmnigentError(
                "Choose permission_mode without terminal_launch_args", code=ErrorCode.INVALID_INPUT
            )
        return {
            LABEL: harness,
            MODE: mode,
            **({EXECUTION: execution_mode} if execution_mode else {}),
        }
    return {}


_MODE_LABELS = {"manual": "Manual", "assisted": "Assisted", "allow-all": "Allow all"}


def _keep_spec_mode(spec: AgentSpec, labels: Mapping[str, str]) -> None:
    """Refuse a mode that asks a person less than the Copilot agent's own ``permission_mode``."""
    from omnigent.errors import ErrorCode, OmnigentError

    own = spec.executor.config.get("permission_mode")
    harness = spec.executor.config.get("harness")
    # Both Copilot harnesses read this key; a mode for another harness says nothing here.
    entry = harness_entry(harness)
    if labels.get(LABEL) not in COPILOT or entry is None or entry.program != "copilot":
        return
    if own in NO_SPEC_MODE:
        return
    freedom = FREEDOM.get(str(own), 0)
    if FREEDOM.get(labels[MODE], 0) > freedom:
        allowed = [name for mode, name in _MODE_LABELS.items() if FREEDOM.get(mode, 0) <= freedom]
        raise OmnigentError(
            f"This agent doesn't allow the permission mode {_MODE_LABELS[labels[MODE]]}. Choose "
            f"{' or '.join(allowed)}.",
            code=ErrorCode.INVALID_INPUT,
        )


def create_labels(
    request: Request,
    body: SessionCreateInput,
    harness: str | None,
    harness_override: str | None,
    spec: AgentSpec | None,
    started_for_another: bool,
) -> dict[str, str]:
    """The review labels of a new session: what a person chooses for a top-level session, or the
    mode an agent or Factory names for a Copilot session."""
    from omnigent.errors import ErrorCode, OmnigentError
    from omnigent.native.bridge_labels import (
        CLAUDE_NATIVE_BRIDGE_ID_LABEL_KEY,
        CODEX_NATIVE_BRIDGE_ID_LABEL_KEY,
    )
    from omnigent.server.routes.scheduled_task_permissions import request_from_agent

    labels: dict[str, str] = {}
    declared = harness_override or (spec.executor.config.get("harness") if spec else None)
    from_agent = request_from_agent(request)
    replacement = (
        CLAUDE_NATIVE_BRIDGE_ID_LABEL_KEY in body.labels
        or CODEX_NATIVE_BRIDGE_ID_LABEL_KEY in body.labels
    )
    if from_agent:
        # A terminal's own replacement (/clear) copies the label its person chose, no arguments.
        chosen = {} if replacement else body.labels
        refuse_without_approvals(harness, body.terminal_launch_args, chosen)
    if (
        not started_for_another
        and body.parent_session_id is None
        and not body.sub_agent_name
        and not replacement
    ):
        labels = review_labels(
            harness,
            declared,
            body.permission_mode,
            body.terminal_launch_args,
            body.labels,
            body.execution_mode,
        )
        # The refusals above hold for an agent's request too, but the choice is a person's.
        if from_agent:
            labels = {}
        if spec is not None:
            _keep_spec_mode(spec, labels)
    if body.execution_mode is not None and EXECUTION not in labels:
        raise OmnigentError(
            "execution_mode is not available for this session", code=ErrorCode.INVALID_INPUT
        )
    if not labels and not replacement:
        # An agent or Factory names a mode as for Claude Code: none that skips approval.
        labels = requested_labels(copilot_form(harness, declared), body)
        if labels and spec is not None:
            _keep_spec_mode(spec, labels)
    return labels


def _reserve(
    original: Callable[[Iterable[str]], None], _module: object
) -> Callable[[Iterable[str]], None]:
    def reject(keys: Iterable[str]) -> None:
        from omnigent.errors import ErrorCode, OmnigentError
        from omnigent.native.bridge_labels import (
            CLAUDE_NATIVE_BRIDGE_ID_LABEL_KEY,
            CODEX_NATIVE_BRIDGE_ID_LABEL_KEY,
        )

        # A native /clear successor copies its predecessor's labels; drop these, never enrol.
        if isinstance(keys, dict) and (
            CLAUDE_NATIVE_BRIDGE_ID_LABEL_KEY in keys or CODEX_NATIVE_BRIDGE_ID_LABEL_KEY in keys
        ):
            for key in REVIEW_LABEL_KEYS + SEEN_LABEL_KEYS:
                keys.pop(key, None)
        present = set(keys)
        if present.intersection(REVIEW_LABEL_KEYS + SEEN_LABEL_KEYS):
            raise OmnigentError("Unattended review is server-owned", code=ErrorCode.INVALID_INPUT)
        original(present)

    return reject


register(
    Patch(
        "omnigent.session_level_cap",
        "reject_level_cap_labels",
        _reserve,
        "fafed520da52ffbd",
        "clients and policies cannot opt in through labels",
    )
)


def _dropped_without_a_person(labels: Mapping[str, str]) -> frozenset[str]:
    """The review labels of a session with *labels* that a copy no person started leaves behind.

    What the person chose stays where the agent's own mode can be looser: manual review, and on
    Copilot also assisted review and a plan. Only Copilot agents set such a mode.
    """
    planned = labels.get(EXECUTION) == "plan"
    kept = labels.get(MODE) == "manual" or (
        labels.get(LABEL) in COPILOT and (labels.get(MODE) == "assisted" or planned)
    )
    if not kept:
        return frozenset(REVIEW_LABEL_KEYS)
    return frozenset(() if planned else (EXECUTION,))


def fork_dropped_label_keys(
    request: Request, source_labels: Mapping[str, str], *, agent_changed: bool
) -> frozenset[str]:
    """The review labels a fork leaves behind; a person's fork of the same agent keeps them.

    A mode is checked against the agent's own only at creation, so another agent takes none.
    """
    from omnigent.server.routes.scheduled_task_permissions import request_from_agent

    seen = frozenset(SEEN_LABEL_KEYS)  # the source's terminal reported them, not the fork's
    if agent_changed:
        return seen.union(REVIEW_LABEL_KEYS)
    return seen | (
        _dropped_without_a_person(source_labels) if request_from_agent(request) else frozenset()
    )


async def fork_mode_labels(
    request: Request,
    mode: str | None,
    agent: Agent,
    agent_cache: AgentCache | None,
    harness_override: str | None,
    *,
    role: bool,
) -> dict[str, str]:
    """The review labels of the Copilot mode a person picks for a fork; none without a pick.

    :param agent: The agent the fork runs, whose own mode the pick does not loosen.
    :param harness_override: The harness the fork runs it on, when not the agent's own.
    :param role: Whether the fork is of a Factory role, which always asks for approval.
    """
    from omnigent.errors import ErrorCode, OmnigentError

    if mode is None:
        return {}
    form, spec = await _form_and_spec(agent, agent_cache, harness_override)
    if form is None or mode not in MODES:
        raise OmnigentError(
            f"permission_mode of a fork must be one of {list(MODES)}, on a GitHub Copilot agent",
            code=ErrorCode.INVALID_INPUT,
        )
    return _chosen_labels(request, spec, mode_labels(form, mode), role=role)


async def _form_and_spec(
    agent: Agent,
    agent_cache: AgentCache | None,
    harness_override: str | None,
    sub_agent_name: str | None = None,
) -> tuple[str | None, AgentSpec]:
    """The form of Copilot that *agent* runs on, ``None`` for another harness, and its file.

    :param sub_agent_name: The worker of *agent* whose own file counts instead.
    """
    import asyncio

    from omnigent.errors import ErrorCode, OmnigentError
    from omnigent.harness_aliases import canonicalize_harness
    from omnigent.runtime import get_agent_cache
    from omnigent.runtime.workflow import _find_spec_by_name

    spec = await asyncio.to_thread(
        (agent_cache or get_agent_cache()).load_spec,
        agent.id,
        agent.bundle_location,
        expand_env=agent.operator_authored,
    )
    if sub_agent_name:
        worker = _find_spec_by_name(spec, sub_agent_name)
        if worker is None:
            # A mirrored sub-agent, or a worker that has left the file: its limit is unknown.
            raise OmnigentError(
                "The permission mode of this sub-agent can't be changed",
                code=ErrorCode.INVALID_INPUT,
            )
        spec = worker
    declared = harness_override or spec.executor.config.get("harness")
    return copilot_form(canonicalize_harness(declared), declared), spec


def _chosen_labels(
    request: Request, spec: AgentSpec, labels: dict[str, str], *, role: bool
) -> dict[str, str]:
    """The review *labels* when a person may choose them for an agent with *spec*."""
    from omnigent.errors import ErrorCode, OmnigentError
    from omnigent.server.routes.scheduled_task_permissions import request_from_agent

    if request_from_agent(request) or (role and labels[MODE] == "allow-all"):
        raise OmnigentError(
            "This permission mode is for a person to choose, and not for a Factory role",
            code=ErrorCode.INVALID_INPUT,
        )
    _keep_spec_mode(spec, labels)
    return labels


async def running_mode_labels(
    request: Request,
    conv: Conversation,
    mode: str,
    agent_store: AgentStore,
    agent_cache: AgentCache | None,
) -> dict[str, str] | None:
    """The review labels of the mode a person picks in a running chat, ``None`` without Copilot."""
    import asyncio

    from omnigent.errors import ErrorCode, OmnigentError
    from omnigent.factory.role_launch import role_requires_approval

    agent = await asyncio.to_thread(agent_store.get, conv.agent_id) if conv.agent_id else None
    if agent is None:
        return None
    form, spec = await _form_and_spec(
        agent, agent_cache, conv.harness_override, conv.sub_agent_name
    )
    if form is None:
        return None
    if mode not in RUNNING_MODES:
        raise OmnigentError(
            f"A running GitHub Copilot chat changes its permission_mode to one of "
            f"{list(RUNNING_MODES)}. Choose another one when you start or fork a chat.",
            code=ErrorCode.INVALID_INPUT,
        )
    # What the person chose in the terminal since; an older runner only names it in the mode.
    seen = conv.labels.get(SEEN_PERMISSION) or conv.labels.get(SEEN_MODE, "").removesuffix(
        "+autopilot"
    )
    if mode == AUTOPILOT:
        if role_requires_approval(conv.labels):
            raise OmnigentError(
                "A goal runs in Autopilot, which is not for a Factory role",
                code=ErrorCode.INVALID_INPUT,
            )
        # The chat keeps its permission mode, also an Allow all that a person started it with.
        permission = conv.labels.get(MODE) or PERMISSION_MODES[0]
        if seen in PERMISSION_MODES:
            permission = min(permission, seen, key=PERMISSION_MODES.index)
        if _AUTOPILOT_PERMISSION.get(form, permission) != permission:
            raise OmnigentError(
                "Copilot ACP runs Autopilot, which a goal needs, only with the permission mode "
                "Allow all. Choose Allow all when you start or fork a chat.",
                code=ErrorCode.INVALID_INPUT,
            )
        labels = {LABEL: form, MODE: permission, EXECUTION: AUTOPILOT}
        return _chosen_labels(request, spec, labels, role=False)
    labels = _chosen_labels(request, spec, mode_labels(form, mode), role=True)
    if mode == "plan" and conv.labels.get(MODE) == "assisted" and seen != "manual":
        # The approved plan goes on with the review the chat had, unless the agent's file has
        # become stricter since or the person chose Manual in the terminal.
        reviewed = {**labels, MODE: "assisted"}
        with contextlib.suppress(OmnigentError):
            _keep_spec_mode(spec, reviewed)
            return reviewed
    return labels


def wrap_fork_connection(original: Callable[..., Any], _module: object) -> Callable[..., Any]:
    """Drop the review labels at the fork route's only label seam, the fork's connection."""

    @functools.wraps(original)
    async def fork_connection(**kwargs: Any) -> Any:
        connection = await original(**kwargs)
        review_keys = fork_dropped_label_keys(
            kwargs["request"], kwargs["source_labels"], agent_changed=kwargs["switching_agent"]
        )
        return dataclasses.replace(
            connection, dropped_label_keys=connection.dropped_label_keys | review_keys
        )

    return fork_connection


def wrap_run_copy_dropped_label_keys(
    original: Callable[..., frozenset[str]], _module: object
) -> Callable[..., frozenset[str]]:
    """A scheduled run copied from a session keeps only its manual review: nobody starts it.

    A run on another agent than the session's keeps none, as a fork does.
    """

    @functools.wraps(original)
    def dropped(source_labels: dict[str, str], *, agent_changed: bool) -> frozenset[str]:
        keys = original(source_labels, agent_changed=agent_changed).union(SEEN_LABEL_KEYS)
        if agent_changed:
            return keys.union(REVIEW_LABEL_KEYS)
        return keys | _dropped_without_a_person(source_labels)

    return dropped


register(
    Patch(
        "omnigent._fork.project_connection_fork",
        "fork_connection",
        wrap_fork_connection,
        None,
        "a fork that no person started drops the review labels that loosen its agent",
    )
)
register(
    Patch(
        "omnigent.server.scheduled.fire",
        "run_copy_dropped_label_keys",
        wrap_run_copy_dropped_label_keys,
        "da9c0fbe6b89cd06",
        "a run copied from a source session keeps only a person's stricter review",
        layer=1,
    )
)


# Surfaces where a person reads an approval card; a script, runner or parent session streams too.
_PERSON_SURFACES = frozenset({"web", "desktop", "ios", "android", "mobile"})
# The interactive REPL that a person starts (``omnigent attach``) says so on its requests; other
# CLI commands and scripts send the same User-Agent but not this header.
VIEWER_HEADER = "x-omnigent-viewer"
REPL_VIEWER = "repl"
# Names the session whose terminal view the runner starts a REPL for. That REPL says so too, as
# ``/switch`` and ``/fork`` in it show another session to the person at that terminal.
HOSTED_REPL_ENV = "OMNIGENT_HOSTED_REPL"
_HOSTED_VIEWER = "hosted:"
# Who has each session open, and where their access is stored; a client that does not say what it
# is does not count. A viewer is ``None`` without sign-in and for the user of a local server.
# The last value tells a stream (``None``) from a terminal, and whether that terminal pops up
# a policy's card.
_person_streams: dict[str, list[tuple[str | None, PermissionStore | None, bool | None]]] = {}
# Per session, the sessions in whose terminal a hosted REPL shows it.
_hosted_views: dict[str, list[str]] = {}
# The terminals that show a policy's card; the runner has no popup for the others.
_POPUP_HARNESSES = ("claude-native", "codex-native", "opencode-native")
# The terminal with the REPL that the runner starts; it shows every card of its session.
_HOSTED_REPL_TERMINAL = "terminal_tui_main"


def viewer_headers() -> dict[str, str]:
    """What the REPL says on its requests: a person reads it, unless the runner started it.

    On Windows the runner's REPL runs from the session's start, opened or not. There the person
    who attaches to its terminal counts.
    """
    host = os.environ.get(HOSTED_REPL_ENV)
    return {VIEWER_HEADER: _HOSTED_VIEWER + host if host else REPL_VIEWER}


def _mark_hosted_repl(original: Callable[..., Any], module: Any) -> Callable[..., Any]:
    """Tell the REPL that the runner starts that no person started it."""

    @functools.wraps(original)
    async def launch(self: Any, *args: Any, **kwargs: Any) -> Any:
        if kwargs.get("resource_role") == module.OMNIGENT_REPL_TERMINAL_ROLE:
            spec = kwargs["spec"]
            env = {**spec.env, HOSTED_REPL_ENV: kwargs.get("session_id") or args[0]}
            kwargs["spec"] = dataclasses.replace(spec, env=env)
        return await original(self, *args, **kwargs)

    return launch


register(
    Patch(
        "omnigent.runner.resource_registry",
        "SessionResourceRegistry.launch_auxiliary_terminal",
        _mark_hosted_repl,
        "9182529caa1c833b",
        "the REPL that the runner starts is not a person watching the session",
    )
)


def _opened_by_person(request: Request, viewer: str | None) -> bool:
    from omnigent.telemetry.surface import resolve_client_surface

    # Upstream tests stream with a request stand-in that has no headers.
    headers = getattr(request, "headers", {})
    if (
        headers.get(VIEWER_HEADER) != REPL_VIEWER
        and resolve_client_surface(headers) not in _PERSON_SURFACES
    ):
        return False
    return _sent_by_person(request, viewer)


def _sent_by_person(connection: HTTPConnection, viewer: str | None) -> bool:
    from omnigent.server.routes.client_credentials import configured_machine_sub
    from omnigent.server.routes.scheduled_task_permissions import request_from_agent

    if request_from_agent(connection):
        return False
    return viewer is None or viewer != configured_machine_sub()


def _hosting_session(request: Request) -> str | None:
    """The session in whose terminal the hosted REPL that sends *request* runs."""
    from omnigent.server.routes.scheduled_task_permissions import request_from_agent

    viewer = getattr(request, "headers", {}).get(VIEWER_HEADER, "")
    if not viewer.startswith(_HOSTED_VIEWER) or request_from_agent(request):
        return None
    return viewer.removeprefix(_HOSTED_VIEWER)


@contextlib.contextmanager
def _listed[Entry](lists: dict[str, list[Entry]], session_id: str, entry: Entry) -> Iterator[None]:
    lists.setdefault(session_id, []).append(entry)
    try:
        yield
    finally:
        lists[session_id].remove(entry)
        if not lists[session_id]:
            del lists[session_id]


def _watching(
    session_id: str, connection: HTTPConnection, viewer: str | None, popup: bool | None = None
) -> contextlib.AbstractContextManager[None]:
    """Count *viewer* as a person who has the session open."""
    # Without a viewer nothing is looked up, and upstream's stand-in has no app.
    watcher = (viewer, connection.app.state.permission_store if viewer else None, popup)
    return _listed(_person_streams, session_id, watcher)


def _may_answer(viewer: str | None, permissions: PermissionStore | None, session_id: str) -> bool:
    """Whether the resolve route lets *viewer* answer a card of the session now."""
    from omnigent.errors import OmnigentError
    from omnigent.runtime import get_conversation_store
    from omnigent.server.routes._auth_helpers import require_access_and_level_sync
    from omnigent.server.routes.sessions.routes_elicitations import ELICITATION_RESOLVE_LEVEL

    if viewer is None:
        return True
    try:
        require_access_and_level_sync(
            viewer, session_id, ELICITATION_RESOLVE_LEVEL, permissions, get_conversation_store()
        )
    except OmnigentError:
        return False
    return True


def _is_watched(session_id: str, popup_only: bool = False) -> bool:
    """Whether a person who may answer the session's cards has it, or one above it, open.

    A sub-agent's card is also shown in every session above it. A terminal shows its agent's own
    questions, but a policy's card only as the popup of its own session: with *popup_only*, no
    other terminal counts. A hosted REPL shows its session to who is at the terminal it runs in.
    """
    from omnigent.runtime import get_conversation_store
    from omnigent.server.routes._sessions.helpers import _ancestor_session_ids

    if not _person_streams:
        return False
    shown_in = (session_id, *_ancestor_session_ids(get_conversation_store(), session_id))
    watchers = {
        (viewer, permissions)
        for shown in shown_in
        for opened in (shown, *_hosted_views.get(shown, ()))
        for viewer, permissions, popup in _person_streams.get(opened, ())
        if (opened == shown or popup)
        and (not popup_only or popup is None or (popup and shown == session_id))
    }
    return any(_may_answer(viewer, permissions, session_id) for viewer, permissions in watchers)


def _count_person_streams(original: Callable[..., Any], _module: object) -> Callable[..., Any]:
    @functools.wraps(original)
    async def stream(request: Any, session_id: str, *args: Any, **kwargs: Any) -> Any:
        viewer = kwargs.get("viewer_user_id")
        counted: contextlib.AbstractContextManager[None] = contextlib.nullcontext()
        if _opened_by_person(request, viewer):
            counted = _watching(session_id, request, viewer)
        elif host := _hosting_session(request):
            counted = _listed(_hosted_views, session_id, host)
        with counted:
            async with contextlib.aclosing(original(request, session_id, *args, **kwargs)) as live:
                async for chunk in live:
                    yield chunk

    return stream


register(
    Patch(
        "omnigent.server.routes._sessions.helpers",
        "_stream_live_events",
        _count_person_streams,
        "7675ff19ea902cae",
        "an approval card is shown only to a person who is watching the session",
    )
)


def _count_typing_person(original: Callable[..., Any], _module: object) -> Callable[..., Any]:
    """Count who can type in the agent's own terminal, or in the REPL that the runner hosts.

    A CLI that attaches to a local tmux itself does not pass here.
    """

    @functools.wraps(original)
    async def relay(websocket: Any, *args: Any, **kwargs: Any) -> Any:
        from omnigent.debug_logging import current_user_id
        from omnigent.entities.session_resources import terminal_resource_id
        from omnigent.native.native_coding_agents import NATIVE_CODING_AGENTS
        from omnigent.server.routes._auth_helpers import attribution_user

        # The attach route authorized this user, and lets only the owner type.
        viewer = attribution_user(current_user_id())
        popups = {
            terminal_resource_id(each.terminal_name, "main"): each.harness in _POPUP_HARNESSES
            for each in NATIVE_CODING_AGENTS
        }
        popups[_HOSTED_REPL_TERMINAL] = True
        popup = popups.get(websocket.path_params.get("terminal_id"))
        counted: contextlib.AbstractContextManager[None] = contextlib.nullcontext()
        if (
            popup is not None
            and websocket.query_params.get("read_only", "false").lower() == "false"
            and _sent_by_person(websocket, viewer)
        ):
            counted = _watching(websocket.path_params["session_id"], websocket, viewer, popup)
        with counted:
            return await original(websocket, *args, **kwargs)

    return relay


register(
    Patch(
        "omnigent.server.routes.terminal_attach",
        "_shuttle_ws_frames",
        _count_typing_person,
        "74e73deb64a8246c",
        "a person who can type in the agent's terminal is watching the session",
    )
)


def gate_wait(labels: Mapping[str, str]) -> float | None:
    """Seconds a card may stay parked when a Copilot gate guards the session, else ``None``.

    The gate denies the call and stops waiting at its own limit, which also covers the policy
    evaluation before the card; a card parked past that could still be accepted for nothing.
    """
    from omnigent.inner.acp_copilot_policy_hook import GATE_REVIEW_SECONDS

    if labels.get(LABEL) not in COPILOT:
        return None
    # A session that runs when the flag goes off keeps its gate, so its stored modes count.
    mode = labels.get(MODE)
    if mode not in PERMISSION_MODES or (
        mode == "manual" and labels.get(EXECUTION) not in ("plan", "autopilot")
    ):
        return None
    return GATE_REVIEW_SECONDS - 60


# Loop time at which this request's ASK reached the gate lock; the gate's own wait began then.
_gate_started: contextvars.ContextVar[float] = contextvars.ContextVar("unattended_gate_started")


def _start_gate_clock(original: Callable[..., Any], _module: object) -> Callable[..., Any]:
    @functools.wraps(original)
    def lock(*args: Any, **kwargs: Any) -> Any:
        import asyncio

        # Outside a running loop nobody waits at the gate, so there is nothing to time.
        with contextlib.suppress(RuntimeError):
            _gate_started.set(asyncio.get_running_loop().time())
        return original(*args, **kwargs)

    return lock


register(
    Patch(
        "omnigent.server.routes._sessions.helpers",
        "_native_ask_gate_lock",
        _start_gate_clock,
        "f6f77e098e7b861f",
        "time spent waiting for the gate lock counts against the gate's limit",
    )
)


# How long the card of an automatic session stays once the last person closed the session.
UNWATCHED_CARD_SECONDS = 300
_WATCH_INTERVAL_SECONDS = 5
# Seconds before each "no" to an MCP server's form. A runner waits for it only once it has the
# reply to its request, which times out after 30 seconds. It hands any other one to the harness,
# and without a harness process it fails the running turn: a "no" never outlives its own turn.
_FORM_ANSWER_DELAYS = (0.5, 2, 5, 10, 15)
# Set when an automatic session's question became a card only because a person was watching.
_shown_to_watcher: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "unattended_shown_to_watcher", default=False
)
# Set when that card is a scheduled run's: only a terminal that pops it up counts as watching.
_popup_only: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "unattended_popup_only", default=False
)


async def _until_unwatched(session_id: str, is_open: Callable[[], bool]) -> bool:
    """Wait until everybody has been gone for the limit; ``False`` if the card closed first."""
    import asyncio

    from sqlalchemy.exc import SQLAlchemyError

    now = asyncio.get_running_loop().time
    last_seen = now()
    popup_only = _popup_only.get()
    while now() - last_seen < UNWATCHED_CARD_SECONDS:
        await asyncio.sleep(_WATCH_INTERVAL_SECONDS)
        if not is_open():
            return False
        # A database that is busy for a moment must not end the watch: the card would stay.
        with contextlib.suppress(SQLAlchemyError):
            if await asyncio.to_thread(_is_watched, session_id, popup_only):
                last_seen = now()
    return True


def _card_is_open(session_id: str, elicitation_id: str) -> Callable[[], bool]:
    from omnigent.runtime import pending_elicitations

    return lambda: (
        pending_elicitations.lookup(elicitation_id, conversation_id=session_id) is not None
    )


async def _expire_when_unwatched(session_id: str, limit: asyncio.Timeout) -> None:
    import asyncio

    # The hold cancels this task once its card closed.
    await _until_unwatched(session_id, lambda: True)
    limit.reschedule(asyncio.get_running_loop().time())


# The event loop itself keeps only a weak reference to a task.
_card_watchers: set[asyncio.Task[None]] = set()


def end_unwatched_card(
    session: Conversation,
    elicitation_id: str,
    conversation_store: ConversationStore,
    agent_store: AgentStore,
    runner_router: RunnerRouter | None,
) -> None:
    """End an MCP call's card, which the runner waits for, once nobody who may answer watches."""
    import asyncio

    async def end() -> None:
        from omnigent.server.routes._sessions.common import get_server_runner_router
        from omnigent.server.routes._sessions.helpers import _apply_pending_policy_ask_writes
        from omnigent.server.routes._sessions.orchestration import _resolve_elicitation

        if not await _until_unwatched(session.id, _card_is_open(session.id, elicitation_id)):
            return
        verdict = {"elicitation_id": elicitation_id, "action": "cancel"}
        # The writes go first, so an approval that arrives meanwhile finds nothing to apply.
        await _apply_pending_policy_ask_writes(
            session.id, session, conversation_store, agent_store, verdict
        )
        # A registry MCP call brings no router of its own.
        router = runner_router or get_server_runner_router()
        await _resolve_elicitation(session.id, verdict, router, conversation_store)

    if _shown_to_watcher.get():
        task = asyncio.create_task(end())
        _card_watchers.add(task)
        task.add_done_callback(_card_watchers.discard)


def _clear_unanswered_card(
    session_id: str, elicitation_id: str, store: ConversationStore | None
) -> None:
    """Take a card away at once: upstream keeps it for a retry that will not come, and a click
    on it meanwhile would be answered "no" unheard."""
    from omnigent.server.routes._sessions.helpers import (
        _publish_elicitation_resolved,
        _publish_elicitation_resolved_to_ancestors,
    )

    _publish_elicitation_resolved(session_id, elicitation_id, reason="unanswered")
    if store:
        _publish_elicitation_resolved_to_ancestors(
            store, session_id, elicitation_id, reason="unanswered"
        )


def _was_answered(session_id: str, elicitation_id: str | None) -> bool:
    """Whether a verdict waits for the hook that asks again under this id.

    A person can answer a card while the poll of its hook is broken, and leave before the hook
    asks again. Upstream then gives the hook that verdict if the question is still the same.
    """
    from omnigent.server._elicitation_registry import _harness_pre_resolved_elicitations
    from omnigent.server.routes._sessions.helpers import (
        _prune_pre_resolved_harness_elicitations,
    )

    if elicitation_id is None:
        return False
    _prune_pre_resolved_harness_elicitations()
    stored = _harness_pre_resolved_elicitations.get(elicitation_id)
    return stored is not None and stored.session_id == session_id and stored.result is not None


def _clear_refused_card(session_id: str, elicitation_id: str | None) -> None:
    """Take away the card of an earlier poll of a hook that is now told "no"."""
    from omnigent.runtime import get_conversation_store

    if elicitation_id and _card_is_open(session_id, elicitation_id)():
        _clear_unanswered_card(session_id, elicitation_id, get_conversation_store())


async def _while_answerable[Answer](
    card: Callable[..., Coroutine[Any, Any, Answer]],
    session_id: str,
    ids: dict[str, Any],
    deadline: float | None,
    watched: bool,
    expired: Answer,
) -> Answer:
    """Await *card* until *deadline*, and with *watched* until nobody has the session open.

    *ids* are the keyword arguments of *card*, which needs a known id to be taken away.
    """
    import asyncio
    import secrets

    ids["elicitation_id"] = ids.get("elicitation_id") or f"elicit_{secrets.token_hex(16)}"
    limit = asyncio.timeout_at(deadline)
    watcher = None
    try:
        async with limit:
            if watched:
                watcher = asyncio.create_task(_expire_when_unwatched(session_id, limit))
            return await card(**ids)
    except TimeoutError:
        if not limit.expired():
            raise
        store = ids.get("conversation_store")
        await asyncio.to_thread(_clear_unanswered_card, session_id, ids["elicitation_id"], store)
        return expired
    finally:
        if watcher is not None:
            watcher.cancel()


def _spec_gate_labels(session_id: str, store: ConversationStore) -> dict[str, str]:
    """The labels of a session without any whose agent's own settings bring a Copilot gate."""
    from omnigent.runtime import get_agent_cache, get_agent_store

    try:
        session = store.get_conversation(session_id)
        if session is None or session.agent_id is None:
            return {}
        agent = get_agent_store().get(session.agent_id)
        if agent is None:
            return {}
        spec = get_agent_cache().load(agent.id, agent.bundle_location, expand_env=True).spec
        harness = session.harness_override or spec.executor.config.get("harness")
        harness = builtin_acp_harness(harness) or harness
        mode = spec.executor.config.get("permission_mode")
    except Exception:
        _logger.debug("could not read the agent of %s", session_id, exc_info=True)
        return {}
    # Only "assisted" does: manual has no gate, and allow-all from a spec is not applied. The
    # terminal takes its mode from the session alone.
    if mode != "assisted" or harness not in ("copilot", "acp:copilot-cli"):
        return {}
    return {LABEL: harness, MODE: mode}


def _bound_ask_hold(original: Callable[..., Any], _module: object) -> Callable[..., Any]:
    @functools.wraps(original)
    async def hold(request: Any, *, session_id: str, phase: Any, **kwargs: Any) -> bool:
        import asyncio

        from omnigent.errors import ElicitationDeclinedError
        from omnigent.spec.types import Phase

        store = kwargs["conversation_store"]
        if phase == Phase.REQUEST:
            # A posted message is held without the question every other path asks before.
            session = await asyncio.to_thread(store.get_conversation, session_id)
            if refusal := ask_disposition(
                session,
                "request",
                kwargs["result"],
                "request",
                kwargs.get("elicitation_id"),
            ):
                raise ElicitationDeclinedError(refusal.feedback)
        labels = (
            await asyncio.to_thread(store.get_labels, session_id, REVIEW_LABEL_KEYS)
            if phase == Phase.TOOL_CALL
            else {}
        )
        if phase == Phase.TOOL_CALL and LABEL not in labels:
            labels = await asyncio.to_thread(_spec_gate_labels, session_id, store)
        bound = gate_wait(labels)
        watched = bound is None and _shown_to_watcher.get()
        if bound is None and not watched:
            return await original(request, session_id=session_id, phase=phase, **kwargs)
        now = asyncio.get_running_loop().time()
        deadline = None if bound is None else _gate_started.get(now) + bound
        # The gate already denied: show no card at all.
        if deadline is not None and deadline <= now:
            return False
        # An expired card is cleared as an unanswered one; approving it later applies nothing.
        return await _while_answerable(
            functools.partial(original, request, session_id=session_id, phase=phase),
            session_id,
            kwargs,
            deadline,
            watched,
            False,
        )

    return hold


register(
    Patch(
        "omnigent.server.routes._sessions.orchestration",
        "_hold_native_ask_gate_impl",
        _bound_ask_hold,
        "98ca0e629cd47d6b",
        "a card nobody can answer any more expires, so a late accept applies nothing",
    )
)


_SCHEDULED_RUN = "scheduled run"


def _automatic_mode(session: Conversation) -> str | None:
    """What makes *session* run without a person, or ``None`` when its questions wait for one.

    A sub-agent has no review labels of its own: it runs in the mode of its root session.
    """
    from omnigent.factory.role_launch import role_requires_approval
    from omnigent.native.permission_modes import AUTOMATIC_REVIEW_PERMISSION_MODES
    from omnigent.runtime import get_conversation_store
    from omnigent.server.scheduled.harness_settings import session_permission_mode
    from omnigent.stores.conversation_store import (
        CREATED_BY_SESSION_LABEL_KEY,
        SCHEDULED_TASK_RUN_LABEL_KEY,
    )

    is_run = SCHEDULED_TASK_RUN_LABEL_KEY in session.labels
    if session.root_conversation_id != session.id:
        root = get_conversation_store().get_conversation(session.root_conversation_id)
        session = root or session
    if is_run or SCHEDULED_TASK_RUN_LABEL_KEY in session.labels:
        return _SCHEDULED_RUN
    harness = session.labels.get(LABEL)
    # A Copilot session that an agent or Factory started has these labels too, but nobody chose
    # to leave it alone: its questions wait, as those of Claude Code do.
    if (
        not harness
        or CREATED_BY_SESSION_LABEL_KEY in session.labels
        or role_requires_approval(session.labels)
    ):
        return None
    if _has_review_picker(harness):
        permission_mode, automatic = session.labels.get(MODE), REVIEW_MODES[1]
    else:
        permission_mode = session_permission_mode(session, harness)
        automatic = AUTOMATIC_REVIEW_PERMISSION_MODES.get(harness)
    return permission_mode if permission_mode == automatic else None


class _UnattendedDisposition:
    id = "unattended"

    def disposition(self, ask: PolicyAsk) -> AskDisposition | None:
        """Reject without applying any of the ASK's deferred writes or interrupting the turn."""
        _shown_to_watcher.set(False)
        _popup_only.set(False)
        session = ask.session
        mode = _automatic_mode(session)
        if mode is None:
            return None
        from omnigent.server.routes._sessions.helpers import session_stream

        # A person who is watching gets the card, and an answer given is heard; only an
        # unwatched session rejects.
        popup_only = mode == _SCHEDULED_RUN
        if _was_answered(session.id, ask.elicitation_id) or _is_watched(session.id, popup_only):
            _shown_to_watcher.set(True)
            _popup_only.set(popup_only)
            return None
        _clear_refused_card(session.id, ask.elicitation_id)

        reason = ask.reason or "Approval required"
        # How the shell policies start the reason for a command they cannot read.
        unread = "Could not check this shell command" in reason
        kind = "unanalysable" if unread else "policy"
        if unread:
            reason = f"{reason} Write the command in a simpler form, so that it can be checked."
        # An ask without a tool carries its phase as the name.
        what = "This" if ask.tool == ask.phase else ask.tool
        # The agent gets the same text, so its reply can say why.
        reason = f"{what} did not run, because nobody is watching this session. {reason}"
        session_stream.publish(
            session.id,
            {
                "type": "response.policy_denied",
                "conversation_id": session.id,
                "phase": ask.phase,
                "tool": ask.tool,
                "kind": kind,
                "mode": mode,
                "reason": reason,
            },
        )
        # An ACP agent learns the reason only with this mark; the other harnesses ignore it. A
        # scheduled run carries no harness label, so it is always marked.
        harness = session.labels.get(LABEL, "acp:")
        rejected_by_acp = harness.startswith("acp:") and harness not in COPILOT
        return AskDisposition(reason, {"unattended_rejection": True} if rejected_by_acp else None)


register_ask_disposition(_UnattendedDisposition())


# What a refused question says: no policy blocked it, and no approval would help.
_NOBODY_WATCHES = "Nobody is watching this session, so the question was answered no."


def _publish_refused_question(session_id: str, params: Mapping[str, Any], mode: str) -> None:
    from omnigent.server.routes._sessions.helpers import session_stream

    preview = str(params.get("content_preview") or "")
    # Codex's preview is its request as JSON, which names no tool.
    tool = "" if preview.startswith("{") else preview.partition("(")[0]
    tool = tool or "question"
    session_stream.publish(
        session_id,
        {
            "type": "response.policy_denied",
            "conversation_id": session_id,
            "phase": params.get("phase") or "tool_call",
            "tool": tool,
            "kind": "question",
            "mode": mode,
            "reason": _NOBODY_WATCHES,
        },
    )


async def refuse_unwatched_question(
    session_id: str,
    event: Mapping[str, Any],
    conversation_store: ConversationStore,
    *,
    registers_later: bool = False,
) -> bool:
    """Answer "no" to a card no policy asked for, when an automatic session has nobody watching.

    For an agent's own permission or question and an MCP server's form. ``True`` keeps the card
    off the stream. A shown card gets the same "no" once nobody watched it for the usual limit.

    :param registers_later: The asker is a runner that starts waiting only after it has this
        request's reply, so the answer is sent a few times.
    """
    import asyncio

    from omnigent.server.routes._sessions.common import _session_active_response_cache

    elicitation_id = event.get("elicitation_id")
    if not isinstance(elicitation_id, str):
        return False
    turn = _session_active_response_cache.get(session_id)
    session = await asyncio.to_thread(conversation_store.get_conversation, session_id)
    if session is None:
        return False
    mode = await asyncio.to_thread(_automatic_mode, session)
    if mode is None:
        return False
    watched = await asyncio.to_thread(_is_watched, session_id)

    async def answer() -> None:
        from omnigent.server.routes._sessions.common import get_server_runner_router
        from omnigent.server.routes._sessions.helpers import _forward_approval_to_runner
        from omnigent.server.routes._sessions.orchestration import _resolve_elicitation

        if watched and not await _until_unwatched(
            session_id, _card_is_open(session_id, elicitation_id)
        ):
            return
        _publish_refused_question(session_id, event.get("params") or {}, mode)
        # "cancel", not "decline": a declined card also interrupts the turn.
        verdict = {
            "elicitation_id": elicitation_id,
            "action": "cancel",
            "content": {"unattended_rejection": _NOBODY_WATCHES},
        }
        router = get_server_runner_router()
        if watched or not registers_later:
            await _resolve_elicitation(session_id, verdict, router, conversation_store)
            return
        for delay in _FORM_ANSWER_DELAYS:
            await asyncio.sleep(delay)
            if _session_active_response_cache.get(session_id) != turn:
                return
            await _forward_approval_to_runner(session_id, verdict, router)

    task = asyncio.create_task(answer())
    _card_watchers.add(task)
    task.add_done_callback(_card_watchers.discard)
    return not watched


def _note_unattended_answer(original: Callable[..., Any], _module: object) -> Callable[..., Any]:
    """In the harness process, keep the reason of that "no" for an agent that can be told it."""

    @functools.wraps(original)
    async def elicit(self: Any, *args: Any, **kwargs: Any) -> Any:
        from omnigent.inner.acp_policy_feedback import note_elicitation_answer

        result = await original(self, *args, **kwargs)
        note_elicitation_answer(result)
        return result

    return elicit


register(
    Patch(
        "omnigent.runtime.harnesses._scaffold",
        "TurnContext.elicit",
        _note_unattended_answer,
        "7863bde387c5724d",
        "an ACP agent is told why its own question was refused in an unwatched session",
    )
)


def _tell_unwatched_answer(original: Callable[..., Any], _module: object) -> Callable[..., Any]:
    from omnigent.inner.unwatched_answer import wrap_ask_question

    return wrap_ask_question(original)


register(
    Patch(
        "omnigent.runtime.harnesses._executor_adapter",
        "ExecutorAdapter._stable_ask_question_handler",
        _tell_unwatched_answer,
        "98aa31f2f9d9e0dc",
        "an agent is told that nobody watches, not that a person dismissed its question",
    )
)


def _bound_own_card(original: Callable[..., Any], _module: object) -> Callable[..., Any]:
    """End a terminal's own questions, which no policy asked, when nobody can answer them.

    Copilot's hook refuses the call after an empty answer and says so to the agent. Claude and
    Codex would ask in their terminal then, so they get a "no", and only in a scheduled run: a
    person who started the session comes back to its questions, also in automatic review.
    """

    @functools.wraps(original)
    async def wait(request: Any, *, session_id: str, params: Any, **kwargs: Any) -> Any:
        import asyncio

        from omnigent.runtime import get_conversation_store
        from omnigent.server.schemas import ElicitationResult

        card = functools.partial(original, request, session_id=session_id, params=params)
        asker = params.policy_name or ""
        # A policy's name is free text, but only a policy's card has one of these phases.
        answers_no = asker.startswith(("claude_native_", "codex_native_")) and (
            params.phase not in ("tool_call", "request", "llm_request")
        )
        if not answers_no and not asker.startswith("copilot_native_"):
            return await card(**kwargs)
        session = await asyncio.to_thread(get_conversation_store().get_conversation, session_id)
        if session is None:
            return await card(**kwargs)
        mode = await asyncio.to_thread(_automatic_mode, session)
        if answers_no and mode != _SCHEDULED_RUN:
            return await card(**kwargs)
        # Claude tells its agent the feedback; the mark is for the answer to Codex.
        no = {"unattended_rejection": _NOBODY_WATCHES, "feedback": _NOBODY_WATCHES}
        refusal = ElicitationResult(action="cancel", content=no) if answers_no else None
        elicitation_id = kwargs.get("elicitation_id")
        if (
            mode
            and not _was_answered(session_id, elicitation_id)
            and not await asyncio.to_thread(_is_watched, session_id)
        ):
            await asyncio.to_thread(_clear_refused_card, session_id, elicitation_id)
            answer = refusal
        else:
            bound = gate_wait(session.labels)
            deadline = None if bound is None else asyncio.get_running_loop().time() + bound
            answer = await _while_answerable(
                card, session_id, kwargs, deadline, bool(mode), refusal
            )
        if mode and refusal and answer is refusal:
            _publish_refused_question(session_id, params.model_dump(), mode)
        return answer

    return wait


register(
    Patch(
        "omnigent.server.routes._sessions.orchestration",
        "_publish_and_wait_for_harness_elicitation",
        _bound_own_card,
        "e21e9f3aad4e4510",
        "a terminal's own question does not wait for a person who is not there",
    )
)


def _codex_goes_on(original: Callable[..., Any], _module: object) -> Callable[..., Any]:
    """Send Codex that "no" as "decline": after "cancel" it also ends the turn."""

    @functools.wraps(original)
    def build_response(self: Any, result: Any) -> Any:
        if result.action == "cancel" and "unattended_rejection" in (result.content or {}):
            result = result.model_copy(update={"action": "decline"})
        return original(self, result)

    return build_response


register(
    Patch(
        "omnigent.server.routes._codex_elicitation",
        "CodexElicitationRequest.build_response",
        _codex_goes_on,
        "76c8f555ccd140d7",
        "a Codex turn goes on after its question was refused in an unwatched session",
    )
)
