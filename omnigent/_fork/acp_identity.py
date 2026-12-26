"""Give each configured ACP agent the id of the program it starts.

The rule is in ``omnigent/acp_builtin_agents.py``. An entry keeps its name and settings; only
its id follows the command. Ids an entry had before stay valid on the host, and the host names
them in its hello, so the server can point an old picker row at the entry
(``omnigent/server/fork_picker_agents.py``).
"""

from __future__ import annotations

import dataclasses
import functools
import json
import logging
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from omnigent._fork.patches import Patch, register
from omnigent.acp_builtin_agents import (
    BUILTIN_ACP_AGENTS,
    builtin_acp_harness,
    builtin_started_by,
)

if TYPE_CHECKING:
    from omnigent.onboarding.acp_auth import AcpAgentEntry

_logger = logging.getLogger(__name__)

_ACP_AUTH = "omnigent.onboarding.acp_auth"
# The server and the web ignore a longer slug.
_MAX_SLUG_LENGTH = 48
# The hello field, and the attribute of the decoded frame.
FORMER_IDS = "acp_former_ids"
_BUILTIN_SLUGS = frozenset(agent.slug for agent in BUILTIN_ACP_AGENTS)
# The reader that ``_agents`` wraps: the config's entries with the slugs of their names.
_read_named: Callable[[dict[str, object] | None], list[AcpAgentEntry]]


def _free_slug(wanted: str, taken: set[str]) -> str:
    slug, count = wanted[:_MAX_SLUG_LENGTH].rstrip("-"), 1
    while slug in taken:
        count += 1
        slug = f"{wanted[: _MAX_SLUG_LENGTH - 4].rstrip('-')}-{count}"
    return slug


def assign_ids(named: list[AcpAgentEntry]) -> list[AcpAgentEntry]:
    """Return *named* in the same order, each with the slug it runs under.

    Entries that are the same built-in agent all become one of them: the one already named
    after the built-in, else the first.
    """
    starts = [builtin_started_by(entry.command) for entry in named]
    taken = {entry.slug for entry in named}
    assigned = []
    for entry, start in zip(named, starts, strict=True):
        slug = entry.slug
        if start and start[1] == start[0].args:
            slug = start[0].slug
            same = [e for e, other in zip(named, starts, strict=True) if other == start]
            entry = next((e for e in same if e.slug == slug), same[0])
        elif start and not slug.startswith(f"{start[0].slug}-"):
            slug = _free_slug(f"{start[0].slug}-{slug}", taken)
        elif not start and builtin_acp_harness(f"acp:{slug}"):
            slug = _free_slug(f"custom-{slug}", taken)
        taken.add(slug)
        assigned.append(dataclasses.replace(entry, slug=slug))
    return assigned


def _agents(original: Any, _module: Any) -> Any:
    global _read_named
    _read_named = original

    @functools.wraps(original)
    def acp_agents(config: dict[str, object] | None = None) -> list[AcpAgentEntry]:
        agents: list[AcpAgentEntry] = []
        for entry in assign_ids(original(config)):
            if entry.slug not in _BUILTIN_SLUGS or entry not in agents:
                agents.append(entry)
        return agents

    return acp_agents


def former_ids(config: dict[str, object] | None = None) -> dict[str, str]:
    """Return the slugs that entries had from their names, with the slug each has now.

    A former slug that claims a built-in is left out: it means the built-in, not that entry.
    """
    named = _read_named(config)
    return {
        old.slug: now.slug
        for old, now in zip(named, assign_ids(named), strict=True)
        if old.slug != now.slug and not builtin_acp_harness(f"acp:{old.slug}")
    }


def _resolve(original: Any, _module: Any) -> Any:
    @functools.wraps(original)
    def resolve_acp_agent(
        slug: str, config: dict[str, object] | None = None
    ) -> AcpAgentEntry | None:
        agent = original(slug, config)
        if agent is None and (now := former_ids(config).get(slug)):
            agent = original(now, config)
        return agent

    return resolve_acp_agent


def _file_mentions(original: Any, _module: Any) -> Any:
    @functools.wraps(original)
    def acp_file_mentions_map(config: dict[str, object]) -> dict[str, bool]:
        mentions = original(config)
        # A session that still carries a former id looks up that id.
        former = former_ids(config).items()
        return {**{f"acp:{old}": mentions[f"acp:{now}"] for old, now in former}, **mentions}

    return acp_file_mentions_map


def _encode_hello(original: Any, module: Any) -> Any:
    @functools.wraps(original)
    def encode_host_frame(frame: Any) -> str:
        text = original(frame)
        if not isinstance(frame, module.HostHelloFrame):
            return text
        try:
            former = former_ids()
        except Exception:
            # A config that cannot be read must not keep the host offline.
            _logger.debug("former ACP agent ids unavailable", exc_info=True)
            return text
        return json.dumps({**json.loads(text), FORMER_IDS: former}) if former else text

    return encode_host_frame


def _decode_hello(original: Any, _module: Any) -> Any:
    @functools.wraps(original)
    def _decode_host_hello(msg: dict[str, Any]) -> Any:
        frame = original(msg)
        former = msg.get(FORMER_IDS)
        setattr(frame, FORMER_IDS, former if isinstance(former, dict) else {})
        return frame

    return _decode_host_hello


for _module_name, _attr, _factory, _fingerprint, _why, _layer in (
    (
        _ACP_AUTH,
        "acp_agents",
        _agents,
        "d80e13e4154c838d",
        "an entry's id follows the program it starts, so one Copilot CLI is one entry",
        1,
    ),
    (
        _ACP_AUTH,
        "resolve_acp_agent",
        _resolve,
        "0fd61fc3122b3854",
        "a session with an id from the entry's name still starts that entry",
        1,
    ),
    (
        _ACP_AUTH,
        "acp_file_mentions_map",
        _file_mentions,
        "4574e5b1d924e872",
        "file mentions keep working in a session with a former id",
        1,
    ),
    (
        "omnigent.host.frames",
        "encode_host_frame",
        _encode_hello,
        "3b6192a395b03aac",
        "tell the server which former ids the host's ACP agents had",
        3,
    ),
    (
        "omnigent.host.frames",
        "_decode_host_hello",
        _decode_hello,
        "af5c1d69f05722eb",
        "read the former ACP agent ids a host names",
        0,
    ),
):
    register(Patch(_module_name, _attr, _factory, _fingerprint, _why, layer=_layer))
