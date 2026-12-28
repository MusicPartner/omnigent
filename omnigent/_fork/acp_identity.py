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
    COPILOT_CLI,
    MAX_ACP_SLUG_LENGTH,
    VARIANT_SEPARATOR,
    builtin_started_by,
)

if TYPE_CHECKING:
    from omnigent.onboarding.acp_auth import AcpAgentEntry

_logger = logging.getLogger(__name__)

_ACP_AUTH = "omnigent.onboarding.acp_auth"
# The hello field, and the attribute of the decoded frame.
FORMER_IDS = "acp_former_ids"
_BUILTIN_SLUGS = frozenset(agent.slug for agent in BUILTIN_ACP_AGENTS)


def _read_named(config: dict[str, object] | None) -> list[AcpAgentEntry]:
    """The config's entries with the slugs of their names: what the installed reader wraps."""
    from omnigent.onboarding import acp_auth

    read: Callable[[dict[str, object] | None], list[AcpAgentEntry]]
    read = acp_auth.acp_agents.read_named  # type: ignore[attr-defined]
    return read(config)


def _free_slug(wanted: str, taken: set[str]) -> str:
    slug, count = wanted[:MAX_ACP_SLUG_LENGTH].rstrip("-"), 1
    while slug in taken:
        count += 1
        slug = f"{wanted[: MAX_ACP_SLUG_LENGTH - 4].rstrip('-')}-{count}"
    return slug


def _has_own_settings(entry: AcpAgentEntry) -> bool:
    """Whether *entry* sets anything besides its name and command, e.g. a model."""
    from omnigent.onboarding.acp_auth import AcpAgentEntry

    # File mentions are on by default for Copilot (``_fork/acp_copilot_file_mentions.py``).
    plain = AcpAgentEntry(entry.slug, entry.name, entry.command, workspace_file_mentions=True)
    return entry != plain


def assign_ids(named: list[AcpAgentEntry]) -> list[AcpAgentEntry]:
    """Return *named* in the same order, each with the slug it runs under.

    Entries that are the same built-in agent all get its slug. When the entry named after the
    built-in changes it or starts another program, no other entry gets that slug.
    """
    starts = [builtin_started_by(entry.command) for entry in named]
    same = [
        start is not None and start[0].is_started_by(start[1]) and not _has_own_settings(entry)
        for entry, start in zip(named, starts, strict=True)
    ]
    changed = {
        entry.slug
        for entry, is_same in zip(named, same, strict=True)
        if entry.slug in _BUILTIN_SLUGS and not is_same
    }
    taken = {entry.slug for entry in named}
    assigned = []
    for entry, start, is_same in zip(named, starts, same, strict=True):
        slug = entry.slug
        if start and (slug == start[0].slug or (is_same and start[0].slug not in changed)):
            slug = start[0].slug
        elif start:
            slug = _free_slug(f"{start[0].slug}{VARIANT_SEPARATOR}{slug}", taken)
        elif slug in _BUILTIN_SLUGS:
            slug = _free_slug(f"custom-{slug}", taken)
        taken.add(slug)
        assigned.append(dataclasses.replace(entry, slug=slug))
    return assigned


def _shown(named: list[AcpAgentEntry]) -> dict[int, AcpAgentEntry]:
    """Return the entries to show by their place in *named*: one for each id.

    Of the entries that are the same built-in agent, that is the one named after it, else the
    first.
    """
    place: dict[str, int] = {}
    assigned = assign_ids(named)
    for index, (old, now) in enumerate(zip(named, assigned, strict=True)):
        if now.slug not in place or old.slug == now.slug:
            place[now.slug] = index
    return {index: assigned[index] for index in sorted(place.values())}


def shown_by_row(rows: list[object]) -> dict[int, AcpAgentEntry]:
    """Return the shown entries by their row in the config's ``agents`` list.

    :raises ValueError: When a row has a setting of the wrong type.
    """

    def _named(some: list[object]) -> list[AcpAgentEntry]:
        return _read_named({"acp": {"agents": some}})

    # The reader skips a row it cannot use.
    used = [index for index, row in enumerate(rows) if _named([row])]
    return {used[place]: _as_shown(entry) for place, entry in _shown(_named(rows)).items()}


def _as_shown(entry: AcpAgentEntry) -> AcpAgentEntry:
    """Return *entry* under the built-in agent's name where it runs under that agent's id.

    Only another spelling of that name changes, whatever arguments and settings the entry has:
    the web names it so by its id. ``_settings`` saves the config's own name.
    """
    from omnigent.onboarding.fork_copilot_names import shown_acp_entry

    if entry.slug != COPILOT_CLI.slug:
        return entry
    # ``shown_acp_entry`` compares the command too; under this id only the name counts.
    command = " ".join((COPILOT_CLI.program, *COPILOT_CLI.args))
    plain = dataclasses.replace(entry, command=command)
    return dataclasses.replace(entry, name=shown_acp_entry(plain).name)


def _agents(original: Any, _module: Any) -> Any:
    @functools.wraps(original)
    def acp_agents(config: dict[str, object] | None = None) -> list[AcpAgentEntry]:
        return [_as_shown(entry) for entry in _shown(original(config)).values()]

    acp_agents.read_named = original  # type: ignore[attr-defined]
    return acp_agents


def _settings(original: Any, _module: Any) -> Any:
    """Keep the entries that are not shown: ``omni setup`` saves the list it was shown."""

    @functools.wraps(original)
    def acp_agents_settings(entries: list[AcpAgentEntry]) -> dict[str, object]:
        named = _read_named(None)
        shown = _shown(named)
        in_config = [(entry.name, entry.command) for entry in named]
        # An entry shown under another name is written with the config's own.
        renamed = {
            (answered.slug, answered.name): entry.name
            for entry in shown.values()
            if (answered := _as_shown(entry)).name != entry.name
        }
        saved = [
            dataclasses.replace(entry, name=renamed.get((entry.slug, entry.name), entry.name))
            for entry in entries
        ]
        for index, entry in enumerate(named):
            # An import can bring an entry that is in the config but not shown.
            present = [(e.name, e.command) for e in saved].count(in_config[index])
            if index not in shown and present < in_config.count(in_config[index]):
                saved.insert(index, entry)
        return original(saved)

    return acp_agents_settings


def former_ids(config: dict[str, object] | None = None) -> dict[str, str]:
    """Return the slugs that entries had from their names, with the slug each has now.

    A built-in's slug is left out: it means the built-in, not another program's entry.
    """
    named = _read_named(config)
    return {
        old.slug: now.slug
        for old, now in zip(named, assign_ids(named), strict=True)
        if old.slug != now.slug and old.slug not in _BUILTIN_SLUGS
    }


def _ran_another_program(slug: str, config: dict[str, object] | None) -> bool:
    """Whether the config's entry with a built-in's *slug* starts another program.

    Sessions from before the rule ran that program under this id. The id cannot tell them from
    new ones, so none starts until the person renames the entry.
    """
    if slug not in _BUILTIN_SLUGS:
        return False
    entries = [entry for entry in _read_named(config) if entry.slug == slug]
    return any(builtin_started_by(entry.command) is None for entry in entries)


def _resolve(original: Any, _module: Any) -> Any:
    @functools.wraps(original)
    def resolve_acp_agent(
        slug: str, config: dict[str, object] | None = None
    ) -> AcpAgentEntry | None:
        if _ran_another_program(slug, config):
            return None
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
        except Exception as exc:  # noqa: BLE001 - logged by type only
            # A config that cannot be read must not keep the host offline. Its error can quote it.
            _logger.debug("former ACP agent ids unavailable (%s)", type(exc).__name__)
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
        "acp_agents_settings",
        _settings,
        "7c0690bc406181da",
        "saving the list never removes an entry that is the same agent as a shown one",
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
