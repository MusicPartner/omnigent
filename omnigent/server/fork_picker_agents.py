"""Fork feature (upstream candidate): picker agents for the ACP agents hosts advertise.

Adds one picker agent per ``acp:<slug>`` readiness key a connected host advertises.
Each is an ordinary built-in row seeded through
``omnigent.server.app._ensure_builtin_agent``; the web picker hides or badges it per
host from that host's ``configured_harnesses`` (agent harness == readiness key).

The rows are shared by all users, so what a person is shown is filtered by the hosts they
own: another person's host adds nothing to it. A project role is filtered by the hosts of
the project's owner, which run it.

Two rows are hidden but kept, so whatever is bound to them keeps working: the headless
Copilot row that earlier versions seeded, and the row of an id that a host's ACP agent had
before its id followed its program (``omnigent/acp_builtin_agents.py``).

What a host says changes a shared row only when the row is the host owner's alone
(``omnigent/server/fork_agent_owners.py``); a row that may be another person's stays as it is.
"""

from __future__ import annotations

import asyncio
import functools
import logging
import threading
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from cachetools import TTLCache

from omnigent.acp_builtin_agents import builtin_acp_harness, is_acp_slug
from omnigent.db.workspace_cache import WorkspaceScopedCache
from omnigent.server.auth import RESERVED_USER_LOCAL
from omnigent.server.fork_agent_owners import agent_users, host_owners

if TYPE_CHECKING:
    from fastapi import Request

    from omnigent.entities import Agent
    from omnigent.server.auth import AuthProvider
    from omnigent.server.schemas import AgentDetailObject, AgentList, AgentObject
    from omnigent.stores import ConversationStore
    from omnigent.stores.host_store import HostStore

_logger = logging.getLogger(__name__)

COPILOT_AGENT_NAME = "copilot"
_ACP_PREFIX = "acp:"
# Ends the name of an agent's row when the row of its id is another person's agent. An id has
# no ``_``, so no host can name such a row.
_SECOND_ROW = "_2"
# The web looks for agents in the first 30 of a person's chats, in either sort order.
_RECENT_CHATS = 100
_RECENT_CHATS_SECONDS = 60


def _new_recent_agents() -> WorkspaceScopedCache[str | None, tuple[object, set[str | None]]]:
    return WorkspaceScopedCache(lambda: TTLCache(maxsize=4096, ttl=_RECENT_CHATS_SECONDS))


@dataclass
class _SeedContext:
    """Stores of the latest startup seeding, reused when a host advertises agents.

    :ivar reserved: Names of the server's own agents, which no host adds.
    :ivar added_by: Per slug, the people whose hosts named it since the server started.
    :ivar former: The rows of former ids, each with the slugs that hosts now have for it.
    :ivar hidden: Those of them that the app hides from New Chat.
    :ivar renamed: Per person, the former ids their hosts named, each with its id now.
    :ivar recent_agents: Per person, the agents of their recent chats, and the hosts' agents
        and hidden rows at that time.
    :ivar lock: Held while a hello changes rows, so two hosts that connect at once cannot each
        miss what the other one has.
    """

    agent_store: Any
    artifact_store: Any
    agent_cache: Any
    allowlist: frozenset[str] | None
    reserved: frozenset[str]
    seeded: set[str] = field(default_factory=set)
    added_by: dict[str, set[str | None]] = field(default_factory=dict)
    former: dict[str, frozenset[str]] = field(default_factory=dict)
    hidden: frozenset[str] = frozenset()
    renamed: dict[str | None, dict[str, str]] = field(default_factory=dict)
    recent_agents: WorkspaceScopedCache[str | None, tuple[object, set[str | None]]] = field(
        default_factory=_new_recent_agents
    )
    lock: threading.Lock = field(default_factory=threading.Lock)


_context: _SeedContext | None = None
# The app whose stores, host registry and hidden names are used.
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
        if is_acp_slug(slug):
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
            agent_store,
            artifact_store,
            agent_cache,
            module.seeded_agent_allowlist(),
            _reserved_names(module),
        )
        seeded = agent_store.get(builtin_agent_id(COPILOT_AGENT_NAME)) is not None
        if seeded and COPILOT_AGENT_NAME not in _operator_owned_names(module):
            suppressed |= {COPILOT_AGENT_NAME}
        _context.former = _read_former(_context)
        _context.hidden = frozenset(_context.former)
        return suppressed | _context.hidden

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
        "genie",
        "nessie",
        app_module._DEBBY_AGENT_NAME,
        app_module._POLLY_AGENT_NAME,
    }
    return frozenset(names | _operator_owned_names(app_module))


def is_reserved_name(slug: str) -> bool:
    """Whether the server's own agents hold *slug*, so no host's agent of that id is offered."""
    from omnigent.server import app as app_module

    return slug in (_context.reserved if _context else _reserved_names(app_module))


def _is_host_agent(context: _SeedContext, agent: Agent) -> bool:
    """Whether a host added *agent*: a built-in row on ``acp:<slug>`` the server does not own."""
    from omnigent.db.utils import builtin_agent_id
    from omnigent.server import app as app_module

    return (
        agent.id == builtin_agent_id(agent.name)
        and agent.name not in context.reserved
        and app_module._may_be_operator_acp_agent(agent, context.agent_cache)
    )


def _runs_slug(context: _SeedContext, agent: Agent) -> str | None:
    """Return the slug that the row of a host's agent starts; ``None`` if it cannot be read."""
    try:
        loaded = context.agent_cache.load(agent.id, agent.bundle_location, expand_env=True)
    except Exception:
        _logger.debug("could not read the bundle of %r", agent.name, exc_info=True)
        return None
    return loaded.spec.executor.harness_kind.removeprefix(_ACP_PREFIX)


def _read_former(context: _SeedContext) -> dict[str, frozenset[str]]:
    """Return the rows that ran as another agent before the server restarted."""
    former: dict[str, frozenset[str]] = {}
    after = None
    while True:
        page = context.agent_store.list(limit=1000, after=after)
        for agent in page.data:
            if _is_host_agent(context, agent):
                slug = _runs_slug(context, agent)
                if slug is not None and slug != agent.name.removesuffix(_SECOND_ROW):
                    former[agent.name] = frozenset({slug})
        if not page.has_more:
            return former
        after = page.last_id


def _person(owner: str | None) -> str | None:
    """Return *owner*, or ``None`` for the only person on a single-user server."""
    return None if owner == RESERVED_USER_LOCAL else owner


def _stored_owners(slug: str) -> set[str | None]:
    host_store = _app.state.host_store if _app is not None else None
    return host_owners(host_store, slug) if host_store is not None else set()


def _is_theirs_alone(agent: Agent, person: str | None, known: set[str | None]) -> bool:
    """Whether *agent* is *person*'s, and nobody else has or uses it.

    :param known: The people who are known to have it, besides those who use it.
    """
    from omnigent.runtime import get_conversation_store

    if person is None:
        return True
    # What uses the row costs more to read, and *known* decides about most rows.
    return known <= {person} and known | agent_users(get_conversation_store(), agent.id) == {
        person
    }


def seed_advertised_acp_agents(
    configured_harnesses: Mapping[str, object] | None, owner: str | None = None
) -> list[str]:
    """Ensure a picker agent for each ``acp:<slug>`` key; return the newly seeded slugs.

    Uses the same seeding helpers as config-defined ACP agents. Idempotent: a slug
    already seeded by this process is skipped, and an existing row is only
    refreshed when a host added it. A row that runs as another agent since its id
    changed stays so unless it is known to be only that of *owner*, the host's owner;
    the agent then gets a second row. A no-op before startup seeding ran.
    """
    context = _context
    slugs = advertised_acp_slugs(configured_harnesses)
    if context is None or not slugs:
        return []
    from omnigent.server import app as app_module
    from omnigent.server.seeded_agents import seeded_agent_allowed

    person = _person(owner)
    created: list[str] = []
    for slug in slugs:
        if slug in context.reserved:
            continue
        people = context.added_by.setdefault(slug, set())
        if slug in context.seeded:
            people.add(person)
            continue
        if not seeded_agent_allowed(slug, context.allowlist):
            continue
        existing = context.agent_store.get_by_name(slug)
        if existing is not None and not _is_host_agent(context, existing):
            continue
        name = slug
        runs = _runs_slug(context, existing) if existing is not None else None
        # After a restart, whoever has the agent that the row runs may be the one it belongs to.
        if (
            existing is None
            or runs is None
            or runs == slug
            or _is_theirs_alone(existing, person, people or _stored_owners(runs))
        ):
            people.add(person)
        else:
            name = f"{slug}{_SECOND_ROW}"
            second = context.agent_store.get_by_name(name)
            if name in context.seeded or (
                second is not None and not _is_host_agent(context, second)
            ):
                continue
        app_module._ensure_builtin_agent(
            context.agent_store,
            context.artifact_store,
            context.agent_cache,
            name=name,
            bundle_bytes=app_module._build_acp_bundle(harness=f"{_ACP_PREFIX}{slug}", name=name),
        )
        context.seeded.add(name)
        context.former.pop(name, None)
        created.append(slug)
    return created


def point_former_rows(connections: list[Any]) -> frozenset[str]:
    """Make the row of an agent's former id run as the agent; return the rows to hide.

    A session, schedule or saved default bound to the row then gets the connection, effort
    and review of the built-in agent. A row keeps its own id while a connected host still
    advertises that id, and when hosts disagree on what it became: each host then resolves
    it. Only an existing row that a host seeded is changed, and only when it is known to be only
    that of the person whose hosts name the former id.

    :param connections: Every connected host, with its ``hello`` and ``owner``.
    """
    context = _context
    if context is None:
        return frozenset()
    from omnigent.server import app as app_module

    advertised: set[str] = set()
    became: dict[str, dict[str | None, set[str]]] = {}
    for connection in connections:
        own = advertised_acp_slugs(connection.hello.configured_harnesses)
        advertised.update(own)
        for old, now in getattr(connection.hello, "acp_former_ids", {}).items():
            if is_acp_slug(old) and now in own and builtin_acp_harness(f"{_ACP_PREFIX}{now}"):
                person = _person(connection.owner)
                became.setdefault(old, {}).setdefault(person, set()).add(now)
                context.renamed.setdefault(person, {})[old] = now
    for old in became.keys() - context.reserved - advertised:
        if len(became[old]) > 1:
            continue
        [(person, slugs)] = became[old].items()
        now = frozenset(slugs)
        slug = next(iter(now)) if len(now) == 1 else old
        row = context.agent_store.get_by_name(old)
        if row is None or not _is_host_agent(context, row) or context.former.get(old) == now:
            continue
        # As when seeding: the row may belong to someone who has the agent that it runs.
        known = _stored_owners(old) | (
            context.added_by.get(old) or _stored_owners(_runs_slug(context, row) or old)
        )
        if not _is_theirs_alone(row, person, known):
            continue
        app_module._ensure_builtin_agent(
            context.agent_store,
            context.artifact_store,
            context.agent_cache,
            name=old,
            bundle_bytes=app_module._build_acp_bundle(harness=f"{_ACP_PREFIX}{slug}", name=old),
        )
        context.former[old] = now
        context.seeded.discard(old)
    return frozenset(context.former)


def wrap_to_agent_object(original: Any) -> Any:
    """Show the hidden row of a former id, which a saved default still opens, as its agent."""

    @functools.wraps(original)
    def _to_agent_object(agent: Any, *args: Any, **kwargs: Any) -> Any:
        shown = original(agent, *args, **kwargs)
        now = _context.former.get(agent.name, ()) if _context and shown.builtin else ()
        return shown.model_copy(update={"name": next(iter(now))}) if len(now) == 1 else shown

    return _to_agent_object


def _host_slugs(user_id: str | None, host_store: HostStore | None) -> set[str] | None:
    """Return the ACP slugs that the hosts of *user_id* have, offline hosts included.

    ``None`` when nothing says which there are: a single-user server without a host store,
    or with a connected host that has not said what it has.
    """
    person = _person(user_id)
    if host_store is None:
        return None if person is None else set()
    slugs: set[str] = set()
    for host in host_store.list_hosts(user_id or RESERVED_USER_LOCAL):
        # A host says nothing until its startup check ends, and nothing if that check fails.
        if host.configured_harnesses is None and host.status == "online":
            if person is None:
                return None
            # Other people have agents too: keep those this person's hosts named before.
            added_by = _context.added_by if _context is not None else {}
            slugs.update(slug for slug, people in added_by.items() if person in people)
        slugs.update(advertised_acp_slugs(host.configured_harnesses))
    return slugs


def _missing(names: Iterable[str], slugs: set[str] | None) -> set[str]:
    """Return those of *names*, agents that hosts added, that are not in *slugs*."""
    if _context is None or slugs is None:
        return set()
    former = _context.former
    return {
        name
        for name in names
        if slugs.isdisjoint({name.removesuffix(_SECOND_ROW), *former.get(name, ())})
    }


def _id_now(name: str, user_id: str | None, slugs: set[str] | None) -> str | None:
    """Return the id that the agent *name* has now on the hosts of *user_id*.

    People who had the same id keep its row, so only their hosts say what it became.

    :param slugs: The agents those hosts have, offline hosts included.
    """
    now = _context.renamed.get(_person(user_id), {}).get(name) if _context is not None else None
    return now if now in (slugs or ()) else None


def _agent_now(agent: Agent, user_id: str | None) -> Agent | None:
    """Return the row of the id that *agent* has now on the hosts of *user_id*. Blocking.

    ``None`` when *agent* is not a former id of theirs, or their hosts still have it.
    """
    context = _context
    if (
        context is None
        or _app is None
        or agent.name not in context.renamed.get(user_id, {})
        or not _is_host_agent(context, agent)
    ):
        return None
    slugs = _host_slugs(user_id, _app.state.host_store)
    now = _id_now(agent.name, user_id, slugs)
    if now is None or not _missing([agent.name], slugs):
        return None
    for name in (now, f"{now}{_SECOND_ROW}"):
        row = context.agent_store.get_by_name(name)
        if row is not None and _runs_slug(context, row) == now:
            return row
    return None


def wrap_validate_session_agent(original: Any) -> Any:
    """Create a chat that asks for a shared former id on the row of the id it has now."""

    @functools.wraps(original)
    async def validate_session_agent(*, user_id: str | None, **kwargs: Any) -> Agent:
        agent = await original(user_id=user_id, **kwargs)
        return await asyncio.to_thread(_agent_now, agent, user_id) or agent

    return validate_session_agent


def _host_agent_names(shown: Iterable[AgentObject]) -> set[str]:
    """Names of the agents in an API answer that hosts added; one that cannot be read counts."""
    reserved = _context.reserved if _context else frozenset()
    return {
        agent.name
        for agent in shown
        if agent.builtin
        and agent.name not in reserved
        and (agent.harness or _ACP_PREFIX).startswith(_ACP_PREFIX)
    }


def _recent_agents(
    context: _SeedContext,
    user_id: str | None,
    slugs: set[str],
    conversation_store: ConversationStore,
) -> set[str | None]:
    """Return the agent ids of the recent chats of *user_id*, read at most once a minute.

    They are read again at once when an agent may have become hidden: the person's hosts have
    other agents (*slugs*), or other rows are hidden. ``None`` reads every chat, which are
    those of the only person on a single-user server.
    """
    state = (slugs, context.hidden)
    known = context.recent_agents.get(user_id)
    if known is None or known[0] != state:
        chats = conversation_store.list_conversations(
            limit=_RECENT_CHATS, owned_by=user_id, sort_by="updated_at"
        )
        known = (state, {chat.agent_id for chat in chats.data})
        context.recent_agents[user_id] = known
    return known[1]


def _uses_own_copilot(context: _SeedContext, recent: set[str | None]) -> bool:
    """Whether the chats of *recent* named ``copilot`` run agents other than the seeded row."""
    from omnigent.db.utils import builtin_agent_id

    if builtin_agent_id(COPILOT_AGENT_NAME) in recent:
        return False
    ids = [agent_id for agent_id in recent if agent_id]
    return COPILOT_AGENT_NAME in context.agent_store.get_names(ids).values()


def _own_page(
    page: AgentList,
    user_id: str | None,
    host_store: HostStore | None,
    conversation_store: ConversationStore | None,
) -> AgentList:
    """Return *page* without the agents that no host of the person has, offline hosts included.

    The web also offers the agents of a person's recent chats, so a hidden agent that those
    chats use is still named; any other hidden host agent is not. It drops every agent with a
    hidden name, so ``copilot`` is not named to a person whose chats of that name run their
    own agent.
    """
    from omnigent.db.utils import builtin_agent_id

    if _context is None:
        return page
    person = _person(user_id)
    added = _host_agent_names(page.data)
    found: set[str] | None = None
    if added or (person and _context.hidden):
        found = _host_slugs(user_id, host_store)
    others = _missing(added, found)
    slugs = found or set()
    # Former ids are other people's business only where there are other people.
    private = others | (_context.hidden if person else frozenset())
    retired = COPILOT_AGENT_NAME in page.suppressed_agent_names
    used: set[str] = set()
    if (private or retired) and conversation_store is not None:
        recent = _recent_agents(_context, person, slugs, conversation_store)
        if retired and _uses_own_copilot(_context, recent):
            private |= {COPILOT_AGENT_NAME}
        used = {name for name in private if builtin_agent_id(name) in recent}
    return page.model_copy(
        update={
            "data": [agent for agent in page.data if agent.name not in others],
            "suppressed_agent_names": sorted((set(page.suppressed_agent_names) - private) | used),
        }
    )


def wrap_agents_router(original: Any) -> Any:
    """Answer ``GET /v1/agents`` and ``GET /v1/agents/{id}`` without other people's host agents."""

    @functools.wraps(original)
    def create_builtin_agents_router(
        *args: Any,
        conversation_store: ConversationStore | None = None,
        auth_provider: AuthProvider | None = None,
        **kwargs: Any,
    ) -> Any:
        from omnigent.errors import ErrorCode, OmnigentError
        from omnigent.server.routes._auth_helpers import require_user

        router = original(
            *args, conversation_store=conversation_store, auth_provider=auth_provider, **kwargs
        )
        routes = {route.endpoint.__name__: route for route in router.routes}
        list_agents = routes["list_builtin_agents"].endpoint
        get_agent = routes["get_agent"].endpoint

        def caller(request: Request) -> tuple[str | None, HostStore | None]:
            host_store = getattr(request.app.state, "host_store", None)
            return require_user(request, auth_provider), host_store

        @functools.wraps(list_agents)
        async def list_own(request: Request, **params: Any) -> AgentList:
            page = await list_agents(request=request, **params)
            if params["scope"] == "user":
                return page
            return await asyncio.to_thread(_own_page, page, *caller(request), conversation_store)

        @functools.wraps(get_agent)
        async def get_own(request: Request, agent_id: str) -> AgentDetailObject:
            agent = await get_agent(request=request, agent_id=agent_id)
            names = _host_agent_names([agent])
            if not names:
                return agent
            user_id, host_store = caller(request)
            slugs = await asyncio.to_thread(_host_slugs, user_id, host_store)
            if not _missing(names, slugs):
                return agent
            now = _id_now(agent.name, user_id, slugs)
            if now is None:
                raise OmnigentError(f"Agent not found: {agent_id!r}", code=ErrorCode.NOT_FOUND)
            return agent.model_copy(update={"name": now, "harness": f"{_ACP_PREFIX}{now}"})

        # ``include_router`` builds the served routes from these.
        routes["list_builtin_agents"].endpoint = list_own
        routes["get_agent"].endpoint = get_own
        return router

    return create_builtin_agents_router


class _WithoutName:
    """An agent store in which no server agent has the name that is looked up."""

    def __init__(self, agent_store: Any) -> None:
        self._agent_store = agent_store

    def __getattr__(self, name: str) -> Any:
        return getattr(self._agent_store, name)

    def get_by_name(self, name: str) -> None:  # noqa: ARG002
        return None


def wrap_install(original: Any) -> Any:
    """Let a person use a name that is only taken by an agent of another person's host."""

    @functools.wraps(original)
    def install_user_agent(
        agent_store: Any, *args: Any, owner: str | None, name: str, **kwargs: Any
    ) -> Agent:
        taken = agent_store.get_by_name(name)
        if taken is not None and _context is not None and _is_host_agent(_context, taken):
            slugs = _host_slugs(owner, _app.state.host_store if _app is not None else None)
            if _missing([name], slugs):
                agent_store = _WithoutName(agent_store)
        return original(agent_store, *args, owner=owner, name=name, **kwargs)

    return install_user_agent


_ROLE_AGENT_MISSING = (
    "The owner's host does not have this agent. Choose another agent, or ask the owner to add it."
)


def _missing_for_role(view: Any, agent: Agent | None) -> bool:
    """Whether a host added *agent* and the project owner's hosts, which run the role, lack it."""
    if agent is None or _context is None or not _is_host_agent(_context, agent):
        return False
    if not hasattr(view, "owner_host_slugs"):
        view.owner_host_slugs = _host_slugs(view.project.user_id, view.host_store)
    return bool(_missing([agent.name], view.owner_host_slugs))


def _unusable_in_role(view: Any, agent: Agent | None) -> bool:
    """Whether the project owner's hosts have *agent* neither under its id nor under a new one."""
    return (
        agent is not None
        and _missing_for_role(view, agent)
        and _id_now(agent.name, view.project.user_id, view.owner_host_slugs) is None
    )


def wrap_add_agent(original: Any) -> Any:
    """Offer a project role, of the agents hosts added, only those of the owner's hosts."""

    @functools.wraps(original)
    def _add_agent(self: Any, choice: dict[str, str], label: str, agent_id: str | None) -> None:
        if choice["from"] == "server" and _missing_for_role(self, self._agent(agent_id)):
            return
        original(self, choice, label, agent_id)

    return _add_agent


def wrap_role_view(original: Any) -> Any:
    """Say that a role's saved agent is not on the owner's hosts."""

    @functools.wraps(original)
    def view(self: Any) -> dict[str, Any]:
        shown = original(self)
        _, agent, _ = self._effective_agent(self.identity.id, self.identity.agent_id)
        if _unusable_in_role(self, agent):
            shown["unavailable"]["agent"] = _ROLE_AGENT_MISSING
        return shown

    return view


def wrap_role_change(original: Any) -> Any:
    """Refuse to save an agent that the owner's hosts do not have."""

    @functools.wraps(original)
    def resolve(self: Any, body: Any) -> dict[str, Any]:
        from fastapi import HTTPException

        changes = original(self, body)
        if body.agent is not None:
            _, agent, _ = self._effective_agent(self.identity.id, changes["agent_id"])
            if _unusable_in_role(self, agent):
                raise HTTPException(status_code=422, detail=_ROLE_AGENT_MISSING)
        return changes

    return resolve


def reserve_agent(agent_id: str | None, agent_store: Any) -> None:
    """Keep the name of an agent the operator registers at startup from the hosts."""
    if agent_id and _context is not None and _context.agent_store is agent_store:
        name = agent_store.get(agent_id).name
        _context.reserved |= {name}
        _context.former.pop(name, None)
        _context.hidden -= {name}


# Names of the agents that schedules use. An agent keeps its name, so each is read once.
_schedule_agents: WorkspaceScopedCache[str, str] = WorkspaceScopedCache()


def _read_schedule_agents(agent_ids: Iterable[str]) -> None:
    """Read the names not read yet, in one query. Blocking: call off the event loop."""
    if _app is None:
        return
    if unread := {agent_id for agent_id in agent_ids if agent_id not in _schedule_agents}:
        _schedule_agents.update(_app.state.agent_store.get_names(list(unread)))


def wrap_schedule_role(original: Any) -> Any:
    """Read the name of a schedule's agent where its reader is checked, in a thread."""

    @functools.wraps(original)
    def scheduled_task_viewer_role(request: Any, task: Any, *args: Any, **kwargs: Any) -> Any:
        role = original(request, task, *args, **kwargs)
        if role is not None:
            _read_schedule_agents([task.agent_id])
        return role

    return scheduled_task_viewer_role


def wrap_schedule_answer(original: Any) -> Any:
    """Add ``agent_name`` to a schedule: its reader may not be offered the agent."""

    @functools.wraps(original)
    def _to_response(task: Any, **kwargs: Any) -> dict[str, Any]:
        return {**original(task, **kwargs), "agent_name": _schedule_agents.get(task.agent_id)}

    return _to_response


def wrap_schedule_list(original: Any) -> Any:
    """Add ``agent_name`` to every schedule of a list."""

    @functools.wraps(original)
    async def _encoded_task_list(build: Any) -> Any:
        def named() -> dict[str, Any]:
            page = build()
            rows = page["scheduled_tasks"]
            _read_schedule_agents(row["agent_id"] for row in rows)
            for row in rows:
                row["agent_name"] = _schedule_agents.get(row["agent_id"])
            return page

        return await original(named)

    return _encoded_task_list


def _use_hello(context: _SeedContext, connection: Any | None, registry: Any | None) -> None:
    """Add what *connection*'s host has, then hide the rows of former ids. Blocking."""
    with context.lock:
        if connection is not None:
            seed_advertised_acp_agents(connection.hello.configured_harnesses, connection.owner)
        if _app is None or registry is None:
            return
        online = [registry.get(host_id) for host_id in registry.online_host_ids()]
        hidden = point_former_rows([connection for connection in online if connection])
        others = _app.state.suppressed_agent_names - context.hidden
        _app.state.suppressed_agent_names = others | hidden
        context.hidden = hidden


async def seed_for_connection(connection: Any | None) -> None:
    """Seed picker agents for the ACP agents *connection*'s host advertises; never raises.

    :param connection: The host's registry connection, or ``None`` when the host is gone.
    """
    try:
        if _context is not None:
            registry = _app.state.host_registry if _app is not None else None
            await asyncio.to_thread(_use_hello, _context, connection, registry)
    except Exception:
        _logger.warning("seeding host-advertised acp agents failed", exc_info=True)
