"""Fork feature (upstream candidate): picker agents for the ACP agents hosts advertise.

Adds one picker agent per ``acp:<slug>`` readiness key a connected host advertises.
Each is an ordinary built-in row seeded through
``omnigent.server.app._ensure_builtin_agent``; the web picker hides or badges it per
host from that host's ``configured_harnesses`` (agent harness == readiness key).

Two rows are hidden but kept, so whatever is bound to them keeps working: the headless
Copilot row that earlier versions seeded, and the row of an id that a host's ACP agent had
before its id followed its program (``omnigent/acp_builtin_agents.py``).
"""

from __future__ import annotations

import asyncio
import functools
import logging
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from omnigent.acp_builtin_agents import builtin_acp_harness

_logger = logging.getLogger(__name__)

COPILOT_AGENT_NAME = "copilot"
_ACP_PREFIX = "acp:"
# What ``slugify`` can produce, bounded so a host cannot mint absurd names.
_SLUG_PATTERN = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_MAX_SLUG_LENGTH = 48


@dataclass
class _SeedContext:
    """Stores of the latest startup seeding, reused when a host advertises agents.

    :ivar former: The rows of former ids, each with the slug it runs as now.
    :ivar hidden: Those of them that the app hides from New Chat.
    """

    agent_store: Any
    artifact_store: Any
    agent_cache: Any
    allowlist: frozenset[str] | None
    seeded: set[str] = field(default_factory=set)
    former: dict[str, str] = field(default_factory=dict)
    hidden: frozenset[str] = frozenset()


_context: _SeedContext | None = None
# The app whose host registry and hidden names the former ids use.
_app: Any | None = None


def use_app(app: Any) -> None:
    """Remember *app*, before any host connects to it."""
    global _app
    _app = app


def advertised_acp_slugs(configured_harnesses: Mapping[str, object] | None) -> list[str]:
    """Return the valid ACP slugs among a host's readiness keys, sorted.

    :param configured_harnesses: The host's readiness map, e.g.
        ``{"acp:copilot-cli": True, "acp": True}``.
    :returns: Valid slugs, e.g. ``["copilot-cli"]``; keys that are not a lowercase
        dash-separated slug (``acp:../x``) are ignored.
    """
    slugs: set[str] = set()
    for key in configured_harnesses or ():
        if not isinstance(key, str) or not key.startswith(_ACP_PREFIX):
            continue
        slug = key[len(_ACP_PREFIX) :]
        if len(slug) <= _MAX_SLUG_LENGTH and _SLUG_PATTERN.fullmatch(slug):
            slugs.add(slug)
    return sorted(slugs)


def _operator_owned_names(app_module: Any) -> frozenset[str]:
    """Names of the operator's own ACP agents and extras, which share the built-in ids."""
    configured = {agent.slug for agent in app_module._configured_acp_agents()[0]}
    return frozenset(configured | app_module._listed_extra_builtin_agent_names())


def wrap_ensure_default_agents(original: Any, module: Any) -> Any:
    """Remember the stores, and hide the headless Copilot row an earlier version seeded.

    New Chat offers the native Copilot entry instead. The row stays, so sessions bound
    to it keep their agent.
    """
    from omnigent.db.utils import builtin_agent_id

    def _ensure_default_agents(
        agent_store: Any, artifact_store: Any, agent_cache: Any
    ) -> frozenset[str]:
        global _context
        suppressed = original(agent_store, artifact_store, agent_cache)
        _context = _SeedContext(
            agent_store, artifact_store, agent_cache, module.seeded_agent_allowlist()
        )
        seeded = agent_store.get(builtin_agent_id(COPILOT_AGENT_NAME)) is not None
        if seeded and COPILOT_AGENT_NAME not in _operator_owned_names(module):
            suppressed |= {COPILOT_AGENT_NAME}
        return suppressed

    return _ensure_default_agents


def _reserved_names(app_module: Any) -> frozenset[str]:
    """Names a host-advertised slug must never take over."""
    from omnigent.acp_cli_harnesses import ACP_CLI_HARNESSES
    from omnigent.native.native_coding_agents import NATIVE_CODING_AGENTS
    from omnigent.server.proactive_agent import PROACTIVE_AGENT_NAME

    names = {agent.agent_name for agent in NATIVE_CODING_AGENTS}
    names |= set(ACP_CLI_HARNESSES)
    names |= {
        COPILOT_AGENT_NAME,
        PROACTIVE_AGENT_NAME,
        "nessie",
        app_module._DEBBY_AGENT_NAME,
        app_module._POLLY_AGENT_NAME,
    }
    return frozenset(names | _operator_owned_names(app_module))


def seed_advertised_acp_agents(configured_harnesses: Mapping[str, object] | None) -> list[str]:
    """Ensure a picker agent for each ``acp:<slug>`` key; return the newly seeded slugs.

    Uses the same seeding helpers as config-defined ACP agents. Idempotent: a slug
    already seeded by this process is skipped, and an existing row is only
    refreshed when it is itself a built-in. A no-op before startup seeding ran.
    """
    context = _context
    slugs = advertised_acp_slugs(configured_harnesses)
    if context is None or not slugs:
        return []
    from omnigent.db.utils import builtin_agent_id
    from omnigent.server import app as app_module
    from omnigent.server.seeded_agents import seeded_agent_allowed

    reserved = _reserved_names(app_module)
    created: list[str] = []
    for slug in slugs:
        if slug in context.seeded or slug in reserved:
            continue
        if not seeded_agent_allowed(slug, context.allowlist):
            continue
        existing = context.agent_store.get_by_name(slug)
        if existing is not None and existing.id != builtin_agent_id(slug):
            continue
        app_module._ensure_builtin_agent(
            context.agent_store,
            context.artifact_store,
            context.agent_cache,
            name=slug,
            bundle_bytes=app_module._build_acp_bundle(harness=f"{_ACP_PREFIX}{slug}", name=slug),
        )
        context.seeded.add(slug)
        context.former.pop(slug, None)
        created.append(slug)
    return created


def point_former_rows(hellos: list[Any]) -> frozenset[str]:
    """Make the row of an agent's former id run as the agent; return the rows to hide.

    A session, schedule or saved default bound to the row then gets the connection, effort
    and review of the built-in agent. A row keeps its own id while a connected host still
    advertises that id, and when hosts disagree on what it became: each host then resolves
    it. Only an existing row that a host seeded is changed.

    :param hellos: The hello of every connected host.
    """
    context = _context
    if context is None:
        return frozenset()
    from omnigent.db.utils import builtin_agent_id
    from omnigent.server import app as app_module

    advertised: set[str] = set()
    became: dict[str, set[str]] = {}
    for hello in hellos:
        own = advertised_acp_slugs(hello.configured_harnesses)
        advertised.update(own)
        for old, now in getattr(hello, "acp_former_ids", {}).items():
            if now in own and builtin_acp_harness(f"{_ACP_PREFIX}{now}"):
                became.setdefault(old, set()).add(now)
    reserved = _reserved_names(app_module) | advertised
    for old in became.keys() - reserved:
        slug = became[old].pop() if len(became[old]) == 1 else old
        row = context.agent_store.get_by_name(old)
        if row is None or row.id != builtin_agent_id(old) or context.former.get(old) == slug:
            continue
        app_module._ensure_builtin_agent(
            context.agent_store,
            context.artifact_store,
            context.agent_cache,
            name=old,
            bundle_bytes=app_module._build_acp_bundle(harness=f"{_ACP_PREFIX}{slug}", name=old),
        )
        context.former[old] = slug
        context.seeded.discard(old)
    return frozenset(context.former)


def wrap_to_agent_object(original: Any) -> Any:
    """Show the hidden row of a former id, which a saved default still opens, as its agent."""

    @functools.wraps(original)
    def _to_agent_object(agent: Any, *args: Any, **kwargs: Any) -> Any:
        shown = original(agent, *args, **kwargs)
        now = _context.former.get(agent.name) if _context and shown.builtin else None
        return shown.model_copy(update={"name": now}) if now else shown

    return _to_agent_object


async def seed_for_connection(connection: Any | None) -> None:
    """Seed picker agents for the ACP agents *connection*'s host advertises; never raises.

    :param connection: The host's registry connection, or ``None`` when the host is gone.
    """
    try:
        if connection is not None:
            await asyncio.to_thread(
                seed_advertised_acp_agents, connection.hello.configured_harnesses
            )
        if _app is None or _context is None:
            return
        registry = _app.state.host_registry
        online = [registry.get(host_id) for host_id in registry.online_host_ids()]
        hidden = await asyncio.to_thread(point_former_rows, [c.hello for c in online if c])
        others = _app.state.suppressed_agent_names - _context.hidden
        _app.state.suppressed_agent_names = others | hidden
        _context.hidden = hidden
    except Exception:
        _logger.warning("seeding host-advertised acp agents failed", exc_info=True)
