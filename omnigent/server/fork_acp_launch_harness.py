"""Keep the slug of ``acp:<slug>`` in the launch frame and in the session-create check.

Upstream shortens a declared ``acp:<slug>`` to ``acp``, so a host cannot tell which agent to
check. Registered through ``omnigent/_fork/acp_readiness.py``. The snapshot keeps ``acp``: the
web offers the ACP controls by that name.

A host on an older version accepts the full id: it shortens it to ``acp`` itself, and an
inference binding for ``acp`` also serves ``acp:<slug>``.

An agent with only ``acp`` starts the first agent in the host's config, so it is refused on a
host that lists none, also when that host has the built-in GitHub Copilot.
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
from collections.abc import Mapping
from contextvars import ContextVar
from typing import TYPE_CHECKING, Any

from omnigent.acp_builtin_agents import COPILOT_CLI, NO_CONFIGURED_AGENT_KEY, UnnamedAcp
from omnigent.errors import ErrorCode, OmnigentError
from omnigent.harness_aliases import canonicalize_harness

if TYPE_CHECKING:
    from omnigent.spec.types import AgentSpec

_logger = logging.getLogger(__name__)

# The session a request is launching and its harness id, read before the frame is encoded.
_launching: ContextVar[tuple[str, str] | None] = ContextVar("acp_launch_harness", default=None)
_NAMES_NO_AGENT = (
    "the agent does not name an ACP agent, and that host's config lists none. Set the agent's "
    f"harness to acp:{COPILOT_CLI.slug} to use GitHub Copilot, or add an ACP agent with "
    "`omni setup` on that host"
)


class AcpHarness(str):
    """The harness id ``acp`` that also carries the full id it was shortened from."""

    full_id: str


def full_harness_id(spec: AgentSpec, override: str | None) -> str:
    """Return the harness id a session on *spec* runs, with an ACP agent's slug.

    An agent embedded in the spec keeps ``acp``: its command is not in the host's config.
    """
    from omnigent.server.routes.sandbox_inference import actual_harness

    if "acp_agent" in spec.executor.config:
        return "acp"
    harness = actual_harness(spec, override)
    return UnnamedAcp(harness) if harness == "acp" else harness


def unnamed_refusal(harness: str | None, readiness: Mapping[str, object] | None) -> str | None:
    """Return why *harness* cannot start on a host with *readiness* that lists no ACP agent."""
    if isinstance(harness, UnnamedAcp) and readiness and NO_CONFIGURED_AGENT_KEY in readiness:
        return _NAMES_NO_AGENT
    return None


def keep_full_id(harness: str | None, spec: AgentSpec | None, override: str | None) -> str | None:
    """Return *harness*; a shortened ``acp`` carries its full id for :func:`create_check_id`."""
    if harness != "acp" or spec is None:
        return harness
    short = AcpHarness(harness)
    short.full_id = full_harness_id(spec, override)
    return short


def create_check_id(harness: str | None) -> str | None:
    """Return the full id of a harness that :func:`keep_full_id` returned."""
    return harness.full_id if isinstance(harness, AcpHarness) else harness


def slug_readiness(
    harness: str | None, readiness: Mapping[str, object] | None
) -> Mapping[str, object] | None:
    """Return *readiness* with the slug's own state as the state of ``acp``.

    A host that does not report the slug keeps its answer for ``acp``.
    """
    if harness and harness.startswith("acp:") and readiness and harness in readiness:
        return {"acp": readiness[harness]}
    return readiness


def session_harness_id(session_id: str) -> str | None:
    """The full harness id that the session of *session_id* runs on, ``None`` when unknown."""
    from omnigent.runtime import get_agent_cache, get_agent_store, get_conversation_store
    from omnigent.runtime.workflow import _find_spec_by_name

    conv = get_conversation_store().get_conversation(session_id)
    agent = get_agent_store().get(conv.agent_id) if conv and conv.agent_id else None
    if conv is None or agent is None:
        return None
    spec = (
        get_agent_cache()
        .load(agent.id, agent.bundle_location, expand_env=agent.operator_authored)
        .spec
    )
    if conv.sub_agent_name:
        spec = _find_spec_by_name(spec, conv.sub_agent_name) or spec
    return full_harness_id(spec, conv.harness_override)


async def remember_launch(session_id: str, readiness: Mapping[str, object] | None) -> None:
    """Read the harness id of the session that is about to launch, off the event loop.

    :raises OmnigentError: when a host with *readiness* has no agent for it.
    """
    try:
        harness = await asyncio.to_thread(session_harness_id, session_id)
    except Exception:
        # The frame then keeps the short id, and the host checks only that.
        _logger.warning("Could not read the harness id of a launching session", exc_info=True)
        harness = None
    if reason := unnamed_refusal(harness, readiness):
        raise OmnigentError(
            f"The session cannot start: {reason}.", code=ErrorCode.HARNESS_NOT_CONFIGURED
        )
    _launching.set((session_id, harness) if harness else None)


def with_full_id(frame: Any) -> Any:
    """Return a launch *frame* with the full id of its session's ACP agent."""
    launching = _launching.get()
    if (
        launching is None
        or launching[0] != frame.session_id
        or canonicalize_harness(frame.harness) != "acp"
        or canonicalize_harness(launching[1]) != "acp"
    ):
        return frame
    return dataclasses.replace(frame, harness=launching[1])
