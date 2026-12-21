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
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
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
    # The runner starting a native terminal or app-server.
    NATIVE_LAUNCH = "native_launch"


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
    executor: Any = None
    """``AGENT_PROCESS`` only: the executor that starts the process, for contributors that
    read its configured command or keep per-launch state on it."""


@dataclass(frozen=True)
class LaunchContribution:
    """What one contributor adds to a launch."""

    env: Mapping[str, str] = field(default_factory=dict)
    """Set after ``env_unset`` is removed."""
    env_unset: frozenset[str] = frozenset()
    """Names removed first (every letter case on Windows)."""
    config_overrides: tuple[str, ...] = ()
    """Codex ``-c`` entries, appended in order."""
    args: tuple[str, ...] = ()
    """Native argv additions, appended in order."""
    model: str | None = None
    """Native launch model; the last contributor to name one wins."""
    skip_catalog_validation: bool = False
    """Transitional: the native launch does not check the model against a catalog."""


@dataclass(frozen=True)
class NativeLaunchPlan:
    """The folded contributions of one launch."""

    env: dict[str, str] | None
    """The composed environment, ``None`` when there was none and nobody contributed one."""
    env_unset: frozenset[str] = frozenset()
    """Every name a contributor removed; a native launch also removes them from the
    environment the child inherits."""
    args: tuple[str, ...] = ()
    config_overrides: tuple[str, ...] = ()
    model: str | None = None
    skip_catalog_validation: bool = False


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
    unset: set[str] = set()
    args: list[str] = []
    overrides: list[str] = []
    model: str | None = None
    skip_catalog_validation = False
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
        args += contribution.args
        overrides += contribution.config_overrides
        model = contribution.model or model
        skip_catalog_validation = skip_catalog_validation or contribution.skip_catalog_validation
    return NativeLaunchPlan(
        env, frozenset(unset), tuple(args), tuple(overrides), model, skip_catalog_validation
    )


def compose_env(request: LaunchRequest) -> dict[str, str] | None:
    """Fold the stage's contributions over ``request.env`` into a new environment.

    :returns: ``None`` when the request has no environment and nobody contributed one.
    """
    return compose_native(request).env


def _launch(
    stage: LaunchStage,
    harness: str,
    env: Mapping[str, str] | None,
    executor: Any = None,
) -> NativeLaunchPlan:
    request = LaunchRequest(stage, harness, harness, None, env, executor=executor)
    return compose_native(request)


def agent_process_env(
    harness: str, env: Mapping[str, str], executor: Any = None
) -> dict[str, str]:
    """The environment *harness*'s worker starts its vendor CLI with."""
    return _launch(LaunchStage.AGENT_PROCESS, harness, env, executor).env or {}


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
        return (
            _launch(LaunchStage.NATIVE_LAUNCH, "claude-native", original(*args, **kwargs)).env
            or {}
        )

    return build


def wrap_codex_provider_config(original: Callable[..., Any]) -> Callable[..., Any]:
    """Append the ``NATIVE_LAUNCH`` overrides to Codex's provider config, native or SDK."""

    @functools.wraps(original)
    async def prepare(*args: Any, **kwargs: Any) -> list[str]:
        overrides: list[str] = await original(*args, **kwargs)
        extra = _launch(LaunchStage.NATIVE_LAUNCH, "codex-native", None).config_overrides
        return [*overrides, *extra] if extra else overrides

    return prepare


def wrap_codex_app_server_argv(original: Callable[..., list[str]]) -> Callable[..., list[str]]:
    """Append the ``NATIVE_LAUNCH`` overrides to every native Codex app-server argv."""

    @functools.wraps(original)
    def build(*, config_overrides: Sequence[str], **kwargs: Any) -> list[str]:
        extra = _launch(LaunchStage.NATIVE_LAUNCH, "codex-native", None).config_overrides
        if extra:
            config_overrides = (*config_overrides, *extra)
        return original(config_overrides=config_overrides, **kwargs)

    return build


def wrap_codex_sdk_spawn(original: Callable[..., Any]) -> Callable[..., Any]:
    """Add the ``AGENT_PROCESS`` overrides to a Codex SDK worker spawn that lacks them."""

    @functools.wraps(original)
    async def spawn(self: Any, overrides: Sequence[str], proc_env: dict[str, str]) -> Any:
        extra = [
            item
            for item in _launch(LaunchStage.AGENT_PROCESS, "codex", None).config_overrides
            if item not in overrides
        ]
        return await original(self, [*overrides, *extra] if extra else overrides, proc_env)

    return spawn
