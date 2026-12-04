"""Fork feature (upstream candidate): extra built-in picker agents.

Adds a Copilot picker agent and one picker agent per ``acp:<slug>`` readiness key
a connected host advertises. Both are ordinary built-in rows seeded through
``omnigent.server.app._ensure_builtin_agent``; the web picker hides or badges them
per host from that host's ``configured_harnesses`` (agent harness == readiness key:
``copilot`` and ``acp:<slug>``).
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

_logger = logging.getLogger(__name__)

COPILOT_AGENT_NAME = "copilot"
COPILOT_HARNESS = "copilot"
_ACP_PREFIX = "acp:"
# What ``slugify`` can produce, bounded so a host cannot mint absurd names.
_SLUG_PATTERN = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_MAX_SLUG_LENGTH = 48
_COPILOT_PROMPT = (
    "You are a coding agent running inside Omnigent on the GitHub Copilot harness. "
    "Help the user with software engineering tasks in their workspace: read and edit "
    "files, run commands, investigate, and implement changes. Explain what you are "
    "doing, and when you finish a task tell the user how to verify it."
)

HostCallback = Callable[[str, str | None], Awaitable[None]]


@dataclass
class _SeedContext:
    """Stores of the latest startup seeding, reused when a host advertises agents."""

    agent_store: Any
    artifact_store: Any
    agent_cache: Any
    allowlist: frozenset[str] | None
    seeded: set[str] = field(default_factory=set)


_context: _SeedContext | None = None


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


def _build_copilot_bundle(app_module: Any) -> bytes:
    import tempfile
    from pathlib import Path

    import yaml

    from omnigent.spec import materialize_bundle

    raw = {
        "spec_version": 1,
        "name": COPILOT_AGENT_NAME,
        "prompt": _COPILOT_PROMPT,
        "executor": {"type": "omnigent", "config": {"harness": COPILOT_HARNESS}},
        "os_env": {"type": "caller_process", "cwd": ".", "sandbox": {"type": "none"}},
    }
    with tempfile.TemporaryDirectory() as tmpdir:
        source = Path(tmpdir) / "src"
        source.mkdir()
        (source / "config.yaml").write_text(yaml.safe_dump(raw, sort_keys=False))
        bundle_dir = materialize_bundle(source, Path(tmpdir) / "bundle")
        return app_module._tar_gz_dir(bundle_dir)


def wrap_ensure_default_acp_agents(original: Any, module: Any) -> Any:
    """Seed the Copilot agent next to the ACP rows and remember the stores."""
    from omnigent.server.seeded_agents import seeded_agent_allowed

    def _ensure_default_acp_agents(
        agent_store: Any,
        artifact_store: Any,
        agent_cache: Any,
        allowlist: frozenset[str] | None = None,
    ) -> frozenset[str]:
        global _context
        owned = original(agent_store, artifact_store, agent_cache, allowlist)
        _context = _SeedContext(agent_store, artifact_store, agent_cache, allowlist)
        if seeded_agent_allowed(COPILOT_AGENT_NAME, allowlist):
            module._ensure_builtin_agent(
                agent_store,
                artifact_store,
                agent_cache,
                name=COPILOT_AGENT_NAME,
                bundle_bytes=_build_copilot_bundle(module),
            )
        return owned | {COPILOT_AGENT_NAME}

    return _ensure_default_acp_agents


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
    names |= {agent.slug for agent in app_module._configured_acp_agents()[0]}
    return frozenset(names | app_module._listed_extra_builtin_agent_names())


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
        created.append(slug)
    return created


def _seed_then(callback: HostCallback | None, host_registry: Any) -> HostCallback:
    async def on_host_event(host_id: str, owner: str | None) -> None:
        connection = host_registry.get(host_id)
        readiness = connection.hello.configured_harnesses if connection is not None else None
        try:
            await asyncio.to_thread(seed_advertised_acp_agents, readiness)
        except Exception:
            _logger.warning("seeding host-advertised acp agents failed", exc_info=True)
        if callback is not None:
            await callback(host_id, owner)

    return on_host_event


def wrap_create_host_tunnel_router(original: Any, _module: Any) -> Any:
    """Seed host-advertised ACP agents before the connect and readiness callbacks run."""

    def create_host_tunnel_router(host_registry: Any, host_store: Any, **kwargs: Any) -> Any:
        for name in ("on_host_connect", "on_host_update"):
            kwargs[name] = _seed_then(kwargs.get(name), host_registry)
        return original(host_registry, host_store, **kwargs)

    return create_host_tunnel_router
