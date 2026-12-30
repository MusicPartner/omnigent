"""Ordered launch contributions from features that are not the harness.

A feature registers one :class:`LaunchContributor` while its topic module imports; the
first composition closes registration. :func:`compose_env` folds the contributions of one
stage, in ``order``, over the environment upstream built and never changes that
environment in place. A contributor that must refuse a launch raises its own error, which
propagates unchanged.

The runtime also owns each session's labels and prepared route (:class:`SessionLaunchState`):
:func:`prepare_session` asks the registered route sources (``omnigent.model_routes``) for the
session's route at init, and every composition for that session sees it. A turn that
arrives before the init has it waits in :func:`session_route_ready` for the same fetch.

Standard library only at import, and ``asyncio`` only on use: every hook process imports the
topic modules, and it adds about 40 ms to each on Windows.
"""

from __future__ import annotations

import dataclasses
import functools
import os
from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextvars import ContextVar
from dataclasses import dataclass, field
from enum import StrEnum
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

from omnigent.model_routes import PreparedRoute, RouteRequest, route_sources, sign_in_adapter

if TYPE_CHECKING:
    import asyncio

    from omnigent.spec.types import AgentSpec


class LaunchStage(StrEnum):
    """Where a harness launch is composed."""

    # End of ``_build_spawn_env_from_spec``; everything that can refuse a launch belongs here.
    WORKER_SPAWN = "worker_spawn"
    # ``process_manager.get_client(env=...)``, with the session's labels.
    WORKER_START = "worker_start"
    # The worker starting the vendor CLI: an ACP agent, the Copilot SDK runtime, a Claude or
    # Codex SDK worker.
    AGENT_PROCESS = "agent_process"
    # Upstream's builders for a native terminal or app-server. The CLI, background titles and
    # model discovery call them too, so there is no session.
    NATIVE_LAUNCH = "native_launch"
    # The runner starting a session's native terminal or app-server, over what the builders
    # made: with the session's labels and route.
    NATIVE_SESSION = "native_session"


@dataclass(frozen=True)
class LaunchRequest:
    """One launch as the contributors see it."""

    stage: LaunchStage
    harness: str
    """Canonical harness id, e.g. ``"acp"``."""
    requested_harness: str
    """The harness as requested, e.g. ``"acp:copilot-cli"``."""
    session_id: str | None
    env: Mapping[str, str] | None = field(repr=False)
    """The environment composed so far (read-only); ``None`` when the harness has none."""
    spec: AgentSpec | None = None
    """``WORKER_SPAWN`` only."""
    chosen_model: str | None = None
    """``WORKER_SPAWN`` only: the session's pick, else the agent's own model; ``None`` when
    neither names one and ``env`` holds at most a default."""
    labels: Mapping[str, str] | None = None
    """The session's labels: the caller's at ``WORKER_START`` and ``NATIVE_SESSION``, else the
    init envelope's."""
    route: PreparedRoute | None = None
    """At ``NATIVE_SESSION`` only the route that launch prepared itself; else the session's
    from :func:`prepare_session`, which :func:`compose_native` fills in."""
    executor: Any = None
    """``AGENT_PROCESS`` only: the executor that starts the process, for contributors that
    read its configured command or keep per-launch state on it."""
    args: tuple[str, ...] = ()
    """Native Copilot at ``NATIVE_SESSION`` only: the arguments upstream built, the person's
    own among them."""


@dataclass(frozen=True)
class LaunchContribution:
    """What one contributor adds to a launch."""

    env: Mapping[str, str] = field(default_factory=dict, repr=False)
    """Set after ``env_unset`` is removed; can hold a key."""
    env_unset: frozenset[str] = frozenset()
    """Names removed first (every letter case on Windows)."""
    config_overrides: tuple[str, ...] = ()
    """Codex ``-c`` entries, appended in order."""
    args: tuple[str, ...] = ()
    """Command-line arguments, appended in order; only native Copilot's launch takes them."""
    drops_route: bool = False
    """This launch does not use the session's route; later contributors see none."""


@dataclass(frozen=True)
class NativeLaunchPlan:
    """The folded contributions of one launch."""

    env: dict[str, str] | None = field(repr=False)
    """The composed environment, ``None`` when there was none and nobody contributed one."""
    env_unset: frozenset[str] = frozenset()
    """Every name a contributor removed; a native launch also removes them from the
    environment the child inherits."""
    config_overrides: tuple[str, ...] = ()
    args: tuple[str, ...] = ()


@dataclass(frozen=True)
class LaunchContributor:
    """A feature's registered contribution to the stages it names."""

    id: str
    order: int
    """Total order, lowest first; a tie is a registration error."""
    stages: frozenset[LaunchStage]
    contribute: Callable[[LaunchRequest], LaunchContribution | None]


@dataclass
class SessionLaunchState:
    """Runtime-owned, per session; created at init, dropped by :func:`forget_session`."""

    labels: Mapping[str, str]
    route: PreparedRoute | None = None
    preparing: asyncio.Task[None] | None = None
    """The fetch of ``route``, which the init and a turn share."""
    fetched_for_turn: bool = False
    """A turn started the fetch before the init asked; that init takes it over."""


# custom-lint: disable-next=workspace-scoped-cache -- session ids are unique per runner
_sessions: dict[str, SessionLaunchState] = {}
#: The session's route while its spawn environment is built, for a builder that would
#: otherwise read the host's own provider setup.
building_route: ContextVar[PreparedRoute | None] = ContextVar("building_route", default=None)


def note_session_labels(session_id: str, labels: Mapping[str, str] | None) -> None:
    """Record the labels of a session's init envelope."""
    new: Mapping[str, str] = labels or {}
    state = _sessions.get(session_id)
    if state is None:
        _sessions[session_id] = SessionLaunchState(MappingProxyType(dict(new)))
        return
    for source in route_sources():
        new = source.merged_labels(state.labels, new)
    state.labels = MappingProxyType(dict(new))


def route_request(session_id: str, harness: str | None, labels: Mapping[str, str]) -> RouteRequest:
    """What a route source is asked for a session; an unset server address stays empty."""
    server_url = os.environ.get("RUNNER_SERVER_URL", "")
    return RouteRequest(session_id, harness, labels, server_url, sign_in_adapter)


async def _fetch_route(state: SessionLaunchState, request: RouteRequest) -> None:
    route = None
    for source in route_sources():
        route = await source.prepare(request)
        if route is not None:
            break
    state.route = route


def _preparing(
    state: SessionLaunchState, session_id: str, harness: str | None
) -> asyncio.Task[None]:
    import asyncio

    if state.preparing is None:
        request = route_request(session_id, harness, state.labels)
        state.preparing = asyncio.create_task(_fetch_route(state, request))
    return state.preparing


async def prepare_session(session_id: str, harness: str | None) -> None:
    """Ask the route sources for the session's route at init; the first answer wins.

    Each init asks anew, unless a fetch is running or a turn made one for it. A source
    that cannot deliver its route answers with a refusal, which every spawn raises until
    a later turn gets another answer; nothing here raises.

    :param session_id: The session being initialized.
    :param harness: Its canonical harness, or ``None`` when the caller does not know it.
    """
    import asyncio

    state = _sessions.get(session_id)
    if state is None:
        return
    if state.preparing and state.preparing.done() and not state.fetched_for_turn:
        state.preparing = None
    state.fetched_for_turn = False
    await asyncio.shield(_preparing(state, session_id, harness))


#: What the session read below calls itself, in its errors and to the wrapper that adds what
#: only an init's labels name.
TURN_LABEL = "session"


async def _can_have_route(harness: str | None, server_client: Any) -> bool:
    for source in route_sources():
        if await source.can_route(harness, server_client):
            return True
    return False


async def _note_labels_at_turn(
    session_id: str, harness: str | None, server_client: Any, turn: Mapping[str, Any]
) -> SessionLaunchState | None:
    """Record the session's labels as of *turn*, unless an init brings them meanwhile."""
    answer: list[Mapping[str, str] | None] = []

    async def read() -> Mapping[str, str] | None:
        from omnigent.runner.native.orchestration import _fetch_native_launch_snapshot

        if not answer:
            labels = None
            if await _can_have_route(harness, server_client):
                snapshot = await _fetch_native_launch_snapshot(
                    server_client=server_client, session_id=session_id, runtime_label=TURN_LABEL
                )
                labels = snapshot.get("labels") or {}
            answer.append(labels)
        return answer[0]

    state = _sessions.get(session_id)
    before = state.labels if state is not None else None
    labels = before if before is not None else await read()
    if labels is None:
        return _sessions.get(session_id)
    for source in route_sources():
        labels = await source.labels_at_turn(labels, turn, read)
    now = _sessions.get(session_id)
    if now is None:
        now = _sessions[session_id] = SessionLaunchState(labels)
    if now.labels is before or now.labels is labels:
        now.labels = MappingProxyType(dict(labels))
    return now


async def session_route_ready(
    session_id: str, harness: str | None, server_client: Any, turn: Mapping[str, Any]
) -> SessionLaunchState | None:
    """Wait for the route before a turn builds its spawn environment.

    A message can arrive while the session's init is still running. The turn waits
    for the init's fetch, or starts it for both; a session without a connection
    gets no answer from any source and does not wait.

    A turn can also arrive with no init at all: it failed, or the runner forgot the session.
    The labels then come from the server, for a harness that a source can route.

    :param turn: The message that starts the turn; it can carry a newer value of a label.
    :returns: The session's state, or ``None`` when no source can route it on this server.
    :raises Exception: When they cannot be read: the session may have a route, and the turn
        would run on the host's own login.
    """
    import asyncio

    initialized = session_id in _sessions
    state = await _note_labels_at_turn(session_id, harness, server_client, turn)
    if state is None:
        return None
    if state.preparing is None:
        state.fetched_for_turn = initialized
    elif state.preparing.done() and state.route is not None and state.route.refusal:
        # A child's init runs before its owner is stored, and a missing key can be added later.
        state.preparing = None
    await asyncio.shield(_preparing(state, session_id, harness))
    return state


def session_launch_state(session_id: str) -> SessionLaunchState | None:
    """What the runner knows of a session; ``None`` before its init and after it was forgotten."""
    return _sessions.get(session_id)


def forget_session(session_id: str) -> None:
    """Drop a closed session's labels and route."""
    _sessions.pop(session_id, None)


_registered: list[LaunchContributor] = []
_frozen: tuple[LaunchContributor, ...] | None = None


#: Given a harness and an agent spec: does the session's credential replace the host's stored key?
replaces_stored_key: list[Callable[[str, Any], bool]] = []


def register_launch_contributor(contributor: LaunchContributor) -> None:
    """Add *contributor*; every feature registers before the first composition."""
    if _frozen is not None:
        raise RuntimeError("launch contributors already frozen")
    for existing in _registered:
        if existing.id == contributor.id:
            raise ValueError(f"launch contributor {contributor.id!r} is already registered")
        if existing.order == contributor.order:
            raise ValueError(
                f"launch contributors {existing.id!r} and {contributor.id!r} share order "
                f"{contributor.order}"
            )
    _registered.append(contributor)


def launch_contributors() -> tuple[LaunchContributor, ...]:
    """Every registered contributor in order; the first call closes registration."""
    global _frozen
    if _frozen is None:
        _frozen = tuple(sorted(_registered, key=lambda contributor: contributor.order))
    return _frozen


def env_replacement(
    before: Mapping[str, str], after: Mapping[str, str]
) -> LaunchContribution | None:
    """The contribution that turns *before* into *after*; ``None`` when they are equal.

    For a contributor whose logic edits an environment copy in place.
    """
    if after == before:
        return None
    return LaunchContribution(env=after, env_unset=frozenset(before) - frozenset(after))


def apply_contribution(env: dict[str, str], contribution: LaunchContribution) -> None:
    """Apply the environment changes of *contribution* to *env* in place."""
    from omnigent.inner.secret_env import remove_env_names

    remove_env_names(env, contribution.env_unset)
    env.update(contribution.env)


def compose_native(request: LaunchRequest) -> NativeLaunchPlan:
    """Fold the stage's contributions over ``request.env``; the request is not changed."""
    env = None if request.env is None else dict(request.env)
    state = _sessions.get(request.session_id) if request.session_id else None
    if state is not None:
        native = request.stage is LaunchStage.NATIVE_SESSION
        request = dataclasses.replace(
            request,
            labels=state.labels if request.labels is None else request.labels,
            # A native launch fetches its own key each time; the session's could be stale.
            route=request.route if native else state.route,
        )
    unset: set[str] = set()
    overrides: list[str] = []
    args: list[str] = []
    for contributor in launch_contributors():
        if request.stage not in contributor.stages:
            continue
        view = None if env is None else MappingProxyType(env)
        contribution = contributor.contribute(dataclasses.replace(request, env=view))
        if contribution is None:
            continue
        env = {} if env is None else env
        apply_contribution(env, contribution)
        unset |= contribution.env_unset
        overrides += contribution.config_overrides
        args += contribution.args
        if contribution.drops_route:
            request = dataclasses.replace(request, route=None)
    return NativeLaunchPlan(env, frozenset(unset), tuple(overrides), tuple(args))


def compose_env(request: LaunchRequest) -> dict[str, str] | None:
    """Fold the stage's contributions over ``request.env`` into a new environment.

    :returns: ``None`` when the request has no environment and nobody contributed one.
    """
    return compose_native(request).env


def _builder_launch(harness: str, env: Mapping[str, str] | None) -> NativeLaunchPlan:
    """The ``NATIVE_LAUNCH`` contributions, which know no session."""
    return compose_native(LaunchRequest(LaunchStage.NATIVE_LAUNCH, harness, harness, None, env))


def _agent_launch(
    harness: str, env: Mapping[str, str] | None, executor: Any = None
) -> NativeLaunchPlan:
    """The ``AGENT_PROCESS`` contributions.

    A worker's launch knows its harness, its environment and, for an ACP agent, the executor.
    Session id, labels and route stay ``None``: the runner applied them when it started the
    worker.
    """
    return compose_native(
        LaunchRequest(LaunchStage.AGENT_PROCESS, harness, harness, None, env, executor=executor)
    )


def agent_process_env(
    harness: str, env: Mapping[str, str], executor: Any = None
) -> dict[str, str]:
    """The environment *harness*'s worker starts its vendor CLI with."""
    return _agent_launch(harness, env, executor).env or {}


def worker_start_env(
    session_id: str,
    harness: str,
    env: Mapping[str, str] | None,
    labels: Mapping[str, str] | None,
    *,
    keep_model: bool = False,
) -> dict[str, str] | None:
    """The environment ``process_manager.get_client`` starts *harness* with.

    :param keep_model: Leave the model out. Another one than the live worker's would replace the
        worker, and the conversation it holds would be gone.
    """
    request = LaunchRequest(
        LaunchStage.WORKER_START, harness, harness, session_id, env, labels=labels
    )
    composed = compose_env(request)
    if keep_model and composed:
        from omnigent.harness_plugins import model_env_keys

        composed.pop(model_env_keys().get(harness, ""), None)
    return composed


def wrap_parse_envelope(original: Callable[..., Any]) -> Callable[..., Any]:
    """Record the labels of every parsed session init envelope."""

    @functools.wraps(original)
    def parse(body: Any) -> Any:
        envelope = original(body)
        if envelope is not None:
            note_session_labels(envelope.session_id, envelope.snapshot.labels)
        return envelope

    return parse


def wrap_ensure_router(original: Callable[..., Awaitable[None]]) -> Callable[..., Awaitable[None]]:
    """Prepare the session's route at init, next to the routing endpoint start."""

    @functools.wraps(original)
    async def ensure(session_id: str, harness: str | None, *args: Any, **kwargs: Any) -> None:
        await original(session_id, harness, *args, **kwargs)
        await prepare_session(session_id, harness)

    return ensure


def wrap_forget(original: Callable[[str], None]) -> Callable[[str], None]:
    """Drop the session's launch state when the runner forgets the session."""

    @functools.wraps(original)
    def forget(session_id: str) -> None:
        original(session_id)
        forget_session(session_id)

    return forget


def wrap_build_spawn_env(original: Callable[..., Any]) -> Callable[..., Any]:
    """Compose the ``WORKER_SPAWN`` contributions over the environment *original* builds."""
    from omnigent.harness_aliases import canonicalize_harness

    @functools.wraps(original)
    def build(spec: AgentSpec, harness: str, *args: Any, **kwargs: Any) -> dict[str, str] | None:
        state = _sessions.get(kwargs.get("session_id") or "")
        token = building_route.set(state.route if state else None)
        try:
            env = original(spec, harness, *args, **kwargs)
        finally:
            building_route.reset(token)
        if env is None:
            return None
        executor = getattr(spec, "executor", None)
        return compose_env(
            LaunchRequest(
                LaunchStage.WORKER_SPAWN,
                canonicalize_harness(harness) or harness,
                harness,
                kwargs.get("session_id"),
                env,
                spec=spec,
                chosen_model=kwargs.get("model_override") or getattr(executor, "model", None),
            )
        )

    return build


def wrap_acp_spawn_env(
    original: Callable[[Any], dict[str, str]],
) -> Callable[[Any], dict[str, str]]:
    """Compose the ``AGENT_PROCESS`` contributions over an ACP agent's spawn environment."""

    @functools.wraps(original)
    def build(self: Any) -> dict[str, str]:
        return agent_process_env("acp", original(self), self)

    return build


def wrap_claude_terminal_env(
    original: Callable[..., dict[str, str]],
) -> Callable[..., dict[str, str]]:
    """Compose the ``NATIVE_LAUNCH`` contributions over the Claude terminal environment."""

    @functools.wraps(original)
    def build(*args: Any, **kwargs: Any) -> dict[str, str]:
        return _builder_launch("claude-native", original(*args, **kwargs)).env or {}

    return build


def wrap_codex_provider_config(original: Callable[..., Any]) -> Callable[..., Any]:
    """Append the ``NATIVE_LAUNCH`` overrides to a native Codex launch's provider config.

    Only the SDK passes a retry policy; its worker gets its own stage's overrides when it is
    spawned (:func:`wrap_codex_sdk_spawn`).
    """

    @functools.wraps(original)
    async def prepare(*args: Any, **kwargs: Any) -> list[str]:
        overrides: list[str] = await original(*args, **kwargs)
        if "retry_policy" in kwargs:
            return overrides
        extra = _builder_launch("codex-native", None).config_overrides
        return [*overrides, *extra] if extra else overrides

    return prepare


def wrap_codex_app_server_argv(original: Callable[..., list[str]]) -> Callable[..., list[str]]:
    """Append the ``NATIVE_LAUNCH`` overrides to every native Codex app-server argv."""

    @functools.wraps(original)
    def build(*, config_overrides: Sequence[str], **kwargs: Any) -> list[str]:
        extra = _builder_launch("codex-native", None).config_overrides
        if extra:
            config_overrides = (*config_overrides, *extra)
        return original(config_overrides=config_overrides, **kwargs)

    return build


def wrap_codex_sdk_spawn(original: Callable[..., Any]) -> Callable[..., Any]:
    """Add the ``AGENT_PROCESS`` overrides to a Codex SDK worker spawn that lacks them."""

    @functools.wraps(original)
    async def spawn(self: Any, overrides: Sequence[str], proc_env: dict[str, str]) -> Any:
        extra = [
            item for item in _agent_launch("codex", None).config_overrides if item not in overrides
        ]
        return await original(self, [*overrides, *extra] if extra else overrides, proc_env)

    return spawn
