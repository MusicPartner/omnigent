"""Ordered launch contributions from features that are not the harness.

A feature registers one :class:`LaunchContributor` while its topic module imports; the
first composition closes registration. :func:`compose_env` folds the contributions of one
stage, in ``order``, over the environment upstream built and never changes that
environment in place. A contributor that must refuse a launch raises its own error, which
propagates unchanged.

Standard library only at import, so topic modules import it cheaply.
"""

from __future__ import annotations

import dataclasses
import functools
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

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
    """``WORKER_START`` only: the session's labels."""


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
