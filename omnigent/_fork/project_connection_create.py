"""Project connections on the session creation paths besides the JSON route.

The JSON route calls :func:`omnigent.project_connections.apply_project_connection_at_create`
itself. Uploaded agents (multipart ``POST /v1/sessions``) and scheduled runs
reach the same :func:`~omnigent.project_connections.connection_for_new_session`
through the wrappers here, so routing, ``enforce`` and ``project_required`` hold
on every path. Everything stays inert while ``project_connections`` is off.
"""

from __future__ import annotations

import asyncio
import functools
import logging
from collections.abc import Iterable
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

from omnigent.errors import ErrorCode, OmnigentError
from omnigent.gateway_models import FAMILY_LABELS
from omnigent.project_connections import (
    ENFORCED_FAMILIES_LABEL_KEY,
    MANAGED_CONNECTION_LABEL_KEY,
    PROJECT_CONNECTION_LABEL_KEY,
    PROJECT_CONNECTION_NOTE_LABEL_KEY,
    ProjectConnectionError,
    connection_for_new_session,
    connection_owner,
    connections_enabled_in,
    connections_from_config,
    harness_family,
    inherited_project_id,
    namespaced_harness,
    project_required_in,
    require_applicable_connection,
    require_project_if_configured,
    session_project_id,
    split_routing_label,
    takes_no_connection,
)

_logger = logging.getLogger(__name__)

#: Labels the server writes for a routed session; a run copied from a source
#: session takes them from its own project, never from the source.
ROUTING_LABEL_KEYS = frozenset(
    {
        PROJECT_CONNECTION_LABEL_KEY,
        MANAGED_CONNECTION_LABEL_KEY,
        PROJECT_CONNECTION_NOTE_LABEL_KEY,
        ENFORCED_FAMILIES_LABEL_KEY,
    }
)


@dataclass(frozen=True)
class UploadConnection:
    """What an uploaded agent's session needs to resolve its project connection.

    :param app_state: The server's ``app.state``.
    :param user_id: The creating user, who owns the project.
    :param project_id: The project the session is filed in, or ``None``.
    :param parent_project_id: The parent session's project, for a child upload.
    :param is_child: Whether the upload creates a child session.
    :param harness: The uploaded spec's harness, e.g. ``"claude-native"``.
    :param executor_auth: The uploaded spec's ``executor.auth``, or ``None``.
    """

    app_state: Any
    user_id: str | None
    project_id: str | None
    parent_project_id: str | None
    is_child: bool
    harness: str | None
    executor_auth: object | None


# Set by the multipart route for the request; read in the worker thread that
# persists the session (``asyncio.to_thread`` copies the context).
_UPLOAD_CONNECTION: ContextVar[UploadConnection | None] = ContextVar(
    "omnigent_upload_connection", default=None
)


def bind_upload_connection(
    app_state: Any,
    user_id: str | None,
    metadata: Any,
    spec: Any,
    parent: Any | None,
) -> None:
    """Record the upload's connection inputs and refuse a required-but-missing project.

    Called by the multipart route once the bundle is validated, before any row or
    worktree exists. Always sets the context, so a previous request's value never
    carries over.

    :param app_state: The server's ``app.state``.
    :param user_id: The creating user.
    :param metadata: The validated ``SessionCreateMetadata``.
    :param spec: The uploaded agent's validated spec.
    :param parent: The authorized parent session of a child upload, or ``None``.
    :raises ProjectConnectionError: When the server requires a project and none was named.
    """
    if not connections_enabled_in(app_state):
        _UPLOAD_CONNECTION.set(None)
        return
    from omnigent.models.model_catalog import spec_harness

    is_child = metadata.parent_session_id is not None
    require_project_if_configured(
        metadata.project_id, is_child=is_child, required=project_required_in(app_state)
    )
    executor = getattr(spec, "executor", None)
    _UPLOAD_CONNECTION.set(
        UploadConnection(
            app_state=app_state,
            user_id=user_id,
            project_id=metadata.project_id,
            parent_project_id=getattr(parent, "project_id", None),
            is_child=is_child,
            harness=namespaced_harness(spec_harness(spec), executor),
            executor_auth=getattr(executor, "auth", None),
        )
    )


def apply_upload_connection(metadata: Any, conversation_store: Any) -> Any:
    """Return *metadata* with the project connection's labels.

    Unchanged when the route recorded no connection inputs (feature off, or a
    caller other than the multipart route).

    :param metadata: The final ``SessionCreateMetadata`` about to be persisted.
    :raises ProjectConnectionError: When enforce cannot be satisfied.
    """
    upload = _UPLOAD_CONNECTION.get()
    if upload is None:
        return metadata
    labels = connection_for_new_session(
        enabled=True,
        # Checked up front by bind_upload_connection.
        required=False,
        project_store=getattr(upload.app_state, "project_store", None),
        project_id=upload.project_id,
        # A parent that is itself a child is filed nowhere: look further up.
        parent_project_id=upload.parent_project_id
        or (
            inherited_project_id(conversation_store, metadata.parent_session_id)
            if upload.is_child
            else None
        ),
        is_child=upload.is_child,
        user_id=upload.user_id,
        harness=upload.harness,
        executor_auth=upload.executor_auth,
        launch_args=metadata.terminal_launch_args,
    )
    if not labels:
        return metadata
    return metadata.model_copy(update={"labels": {**metadata.labels, **labels}})


def _bundle_changed(artifact_store: Any, location: str, uploaded: bytes) -> bool:
    """Whether *uploaded* holds other files than the bundle stored at *location*. Blocking.

    The location does not tell: it can name the files or the archive, whose bytes differ each
    time it is made.
    """
    from omnigent.server.bundles import bundle_content_digest

    digest = bundle_content_digest(uploaded)
    try:
        return digest is None or digest != bundle_content_digest(artifact_store.get(location))
    except Exception:  # any store failure; the upload is then checked as a new one
        _logger.warning("could not read the bundle %s", location, exc_info=True)
        return True


async def refuse_replaced_agent(
    app_state: Any,
    conversation_store: Any,
    conversation: Any,
    spec: Any,
    artifact_store: Any,
    agent: Any,
    bundle: bytes,
) -> None:
    """Refuse a new bundle for a session's agent that leaves the project's connection.

    Other sessions of the agent, and its sub-agents, are checked when they start.

    :param conversation: The session whose agent is replaced.
    :param spec: The new bundle's validated spec.
    :param agent: The agent as it is stored now; the same files again are not refused.
    :raises ProjectConnectionError: When the new harness cannot use the session's connection,
        or needs one that the project enforces and the session does not have.
    """
    if not connections_enabled_in(app_state):
        return

    def check() -> None:
        try:
            _require_connection_kept(app_state, conversation_store, conversation, spec)
        except ProjectConnectionError as exc:
            if _bundle_changed(artifact_store, agent.bundle_location, bundle):
                raise ProjectConnectionError(f"The agent was not replaced. {exc.message}") from exc

    await asyncio.to_thread(check)


def _require_connection_kept(
    app_state: Any, conversation_store: Any, conversation: Any, spec: Any
) -> None:
    from omnigent.models.model_catalog import spec_harness
    from omnigent.runtime.workflow import _find_spec_by_name

    if conversation.sub_agent_name:
        spec = _find_spec_by_name(spec, conversation.sub_agent_name)
        if spec is None:
            return  # nothing left that the session could start
    harness = namespaced_harness(
        conversation.harness_override or spec_harness(spec), spec.executor
    )
    family = harness_family(harness)
    routed, _ = split_routing_label(conversation.labels.get(PROJECT_CONNECTION_LABEL_KEY))
    if routed is not None:
        if family != routed:
            # A project that requires a connection refuses a new session with it too.
            which = "another" if takes_no_connection(harness) else "that"
            raise ProjectConnectionError(
                f"This session uses the project's {FAMILY_LABELS[routed]} connection, which the "
                f"new agent can't use. Start a new session with {which} agent."
            )
        if spec.executor.auth is None:
            return
    project_id = session_project_id(conversation_store, conversation)
    owner = connection_owner(conversation_store, conversation)
    project = app_state.project_store.get(project_id, user_id=owner) if project_id else None
    if project is None:
        return
    require_applicable_connection(
        project_config=project.config,
        harness=harness,
        executor_auth=spec.executor.auth,
        launch_args=None,
    )
    if routed is not None:
        return
    binding = connections_from_config(project.config).get(family or "")
    if binding is not None and binding.enforce:
        raise ProjectConnectionError(
            f"This project requires its {FAMILY_LABELS[binding.family]} connection, and this "
            "session doesn't use it. Start a new session in the project with the new agent."
        )


def wrap_persist_uploaded_agent(original: Any, _module: Any) -> Any:
    """Apply the connection before a session is persisted for a reused uploaded agent."""

    @functools.wraps(original)
    def persist(conversation_store: Any, metadata: Any, *args: Any, **kwargs: Any) -> Any:
        metadata = apply_upload_connection(metadata, conversation_store)
        return original(conversation_store, metadata, *args, **kwargs)

    return persist


def wrap_persist_stored_bundle(original: Any, module: Any) -> Any:
    """Apply the connection before a newly stored bundle's session is persisted.

    A refusal deletes the bundle the caller already stored, as a failed insert does.
    """

    @functools.wraps(original)
    def persist(
        conversation_store: Any, artifact_store: Any, metadata: Any, *args: Any, **kwargs: Any
    ) -> Any:
        try:
            metadata = apply_upload_connection(metadata, conversation_store)
        except ProjectConnectionError:
            location = kwargs.get("agent_bundle_location")
            if location is not None:
                module._delete_stored_session_bundle_after_failure(artifact_store, location)
            raise
        return original(conversation_store, artifact_store, metadata, *args, **kwargs)

    return persist


def wrap_scheduled_launch_options(original: Any, module: Any) -> Any:
    """Apply the task's project connection to a scheduled run's labels.

    A run whose connection cannot apply fails with ``project_connection_refused``, and so
    does one that may need a connection and cannot find out whether the feature is on.
    """

    @functools.wraps(original)
    async def launch_options(
        deps: Any, task: Any, *, harness: str | None, executor: Any, **kwargs: Any
    ) -> tuple[list[str] | None, dict[str, str]]:
        launch_args, labels = await original(
            deps, task, harness=harness, executor=executor, **kwargs
        )
        try:
            enabled = connections_enabled_in(deps.app_state)
        except Exception as exc:
            _logger.warning("could not read whether connections are on", exc_info=True)
            if task.project_id is None and not getattr(deps.app_state, "project_required", 0):
                return launch_args, labels
            raise module._CannotLaunchScheduledFire(
                "This run was not started. Omnigent could not check whether its project "
                "enforces a connection, and the run could have used the computer's own login. "
                "Run the task again. If that fails too, ask the person who runs the Omnigent "
                "server to look in its log.",
                error_code="project_connection_refused",
            ) from exc
        if not enabled:
            return launch_args, labels
        try:
            routing = await scheduled_connection(
                deps, task, launch_args, harness=harness, executor=executor
            )
        except ProjectConnectionError as exc:
            raise module._CannotLaunchScheduledFire(
                exc.message, error_code="project_connection_refused"
            ) from exc
        return launch_args, {**labels, **routing}

    return launch_options


async def scheduled_connection(
    deps: Any, task: Any, launch_args: list[str] | None, *, harness: str | None, executor: Any
) -> dict[str, str]:
    """Resolve a scheduled run's project connection, as its owner.

    :param deps: The fire path's ``FireDeps``.
    :param task: The ``ScheduledTask`` being fired.
    :param launch_args: The run's launch args.
    :param harness: The task agent's harness, as the fire path resolved it.
    :param executor: The task agent's executor spec, or ``None``.
    :returns: The connection labels to stamp on the run's session.
    :raises ProjectConnectionError: When a project is required and the task has none,
        or enforce cannot be satisfied.
    """
    import asyncio

    owner = task.user_id if task.user_id is not None else deps.single_user_owner
    return await asyncio.to_thread(
        connection_for_new_session,
        enabled=True,
        required=project_required_in(deps.app_state),
        project_store=deps.project_store,
        project_id=task.project_id,
        parent_project_id=None,
        is_child=False,
        user_id=owner,
        harness=namespaced_harness(harness, executor),
        executor_auth=getattr(executor, "auth", None),
        launch_args=launch_args,
    )


def wrap_run_copy_dropped_label_keys(original: Any, _module: Any) -> Any:
    """A run copied from a source session drops the source's routing labels."""

    @functools.wraps(original)
    def dropped(source_labels: dict[str, str], *, agent_changed: bool) -> frozenset[str]:
        return original(source_labels, agent_changed=agent_changed) | ROUTING_LABEL_KEYS

    return dropped


def _refuse_routing_labels(labels: Iterable[str] | None) -> None:
    if labels and not ROUTING_LABEL_KEYS.isdisjoint(labels):
        raise OmnigentError(
            "Project connection labels are server-owned", code=ErrorCode.INVALID_INPUT
        )


def wrap_reject_server_reserved_label_seed(original: Any, _module: Any) -> Any:
    """Clients cannot set the routing labels: the server writes them at creation."""

    @functools.wraps(original)
    def reject(labels: dict[str, str] | None, *, at_creation: bool = False) -> None:
        from omnigent.native.bridge_labels import (
            CLAUDE_NATIVE_BRIDGE_ID_LABEL_KEY,
            CODEX_NATIVE_BRIDGE_ID_LABEL_KEY,
        )

        original(labels, at_creation=at_creation)
        bridges = {CLAUDE_NATIVE_BRIDGE_ID_LABEL_KEY, CODEX_NATIVE_BRIDGE_ID_LABEL_KEY}
        if at_creation and labels and not bridges.isdisjoint(labels):
            # A native /clear copies its predecessor's labels; the project sets these anew.
            for key in ROUTING_LABEL_KEYS:
                labels.pop(key, None)
        _refuse_routing_labels(labels)

    return reject


def wrap_reject_policy_label_writes(original: Any, _module: Any) -> Any:
    """No policy or agent bundle can take a session off its connection through a label."""

    @functools.wraps(original)
    def reject(keys: Iterable[str]) -> None:
        present = set(keys)
        original(present)
        _refuse_routing_labels(present)

    return reject
