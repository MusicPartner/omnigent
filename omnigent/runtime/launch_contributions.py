"""Ordered launch contributions from features that are not the harness.

A feature registers one :class:`LaunchContributor` while its topic module imports; the
first composition closes registration. :func:`compose_env` folds the contributions of one
stage, in ``order``, over the environment upstream built and never changes that
environment in place. A contributor that must refuse a launch raises its own error, which
propagates unchanged.

The runtime also owns each session's labels and prepared route (:class:`SessionLaunchState`):
:func:`prepare_session` asks the registered route sources (``omnigent.model_routes``) for the
session's route once at init, and every composition for that session sees it.

Standard library only at import, so topic modules import it cheaply.
"""

from __future__ import annotations

import dataclasses
import functools
import os
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

from omnigent.model_routes import PreparedRoute, RouteRequest, route_sources, sign_in_adapter

if TYPE_CHECKING:
    from omnigent.spec.types import AgentSpec


class LaunchStage(StrEnum):
    """Where in the runner a harness launch is composed."""

    # End of ``_build_spawn_env_from_spec``; everything that can refuse a launch belongs here.
    WORKER_SPAWN = "worker_spawn"
    # ``process_manager.get_client(env=...)``, with the session's labels.
    WORKER_START = "worker_start"


@dataclass(frozen=True)
class LaunchRequest:
    """One launch as the contributors see it."""

    stage: LaunchStage
    harness: str
    """Canonical harness id, e.g. ``"acp"``."""
    requested_harness: str
    """The harness as requested, e.g. ``"acp:copilot-cli"``."""
    session_id: str | None
    env: Mapping[str, str] | None
    """The environment composed so far (read-only); ``None`` when the harness has none."""
    spec: AgentSpec | None = None
    """``WORKER_SPAWN`` only."""
    labels: Mapping[str, str] | None = None
    """The session's labels: the caller's at ``WORKER_START``, else the init envelope's."""
    route: PreparedRoute | None = None
    """The session's route from :func:`prepare_session`; filled in by :func:`compose_env`."""


@dataclass(frozen=True)
class LaunchContribution:
    """Environment changes one contributor makes."""

    env: Mapping[str, str] = field(default_factory=dict)
    """Set after ``env_unset`` is removed."""
    env_unset: frozenset[str] = frozenset()
    """Names removed first (every letter case on Windows)."""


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


# custom-lint: disable-next=workspace-scoped-cache -- session ids are unique per runner
_sessions: dict[str, SessionLaunchState] = {}


def note_session_labels(session_id: str, labels: Mapping[str, str] | None) -> None:
    """Record the labels of a session's init envelope."""
    frozen = MappingProxyType(dict(labels or {}))
    state = _sessions.get(session_id)
    if state is None:
        _sessions[session_id] = SessionLaunchState(frozen)
    else:
        state.labels = frozen


async def prepare_session(session_id: str, harness: str | None) -> None:
    """Ask the route sources for the session's route; the first answer wins.

    A source that cannot deliver its route answers with a refusal, which every spawn
    of the session then raises; nothing here raises.

    :param session_id: The session being initialized.
    :param harness: Its canonical harness, or ``None`` when the caller does not know it.
    """
    state = _sessions.get(session_id)
    if state is None:
        return
    request = RouteRequest(
        session_id,
        harness,
        state.labels,
        os.environ.get("RUNNER_SERVER_URL", ""),
        sign_in_adapter,
    )
    route = None
    for source in route_sources():
        route = await source.prepare(request)
        if route is not None:
            break
    state.route = route


def forget_session(session_id: str) -> None:
    """Drop a closed session's labels and route."""
    _sessions.pop(session_id, None)


_registered: list[LaunchContributor] = []
_frozen: tuple[LaunchContributor, ...] | None = None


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


def compose_env(request: LaunchRequest) -> dict[str, str] | None:
    """Fold the stage's contributions over ``request.env`` into a new environment.

    :returns: ``None`` when the request has no environment and nobody contributed one.
    """
    from omnigent.inner.secret_env import remove_env_names

    env = None if request.env is None else dict(request.env)
    state = _sessions.get(request.session_id) if request.session_id else None
    if state is not None:
        request = dataclasses.replace(
            request,
            labels=state.labels if request.labels is None else request.labels,
            route=state.route,
        )
    for contributor in launch_contributors():
        if request.stage not in contributor.stages:
            continue
        view = None if env is None else MappingProxyType(env)
        contribution = contributor.contribute(dataclasses.replace(request, env=view))
        if contribution is None:
            continue
        env = {} if env is None else env
        remove_env_names(env, contribution.env_unset)
        env.update(contribution.env)
    return env


def worker_start_env(
    session_id: str,
    harness: str,
    env: Mapping[str, str] | None,
    labels: Mapping[str, str] | None,
) -> dict[str, str] | None:
    """The environment ``process_manager.get_client`` starts *harness* with."""
    request = LaunchRequest(
        LaunchStage.WORKER_START, harness, harness, session_id, env, labels=labels
    )
    return compose_env(request)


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
        env = original(spec, harness, *args, **kwargs)
        if env is None:
            return None
        return compose_env(
            LaunchRequest(
                LaunchStage.WORKER_SPAWN,
                canonicalize_harness(harness) or harness,
                harness,
                kwargs.get("session_id"),
                env,
                spec=spec,
            )
        )

    return build
