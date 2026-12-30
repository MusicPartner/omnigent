"""The names that hosts give their ACP agents, for the harness catalog of the host's owner.

A host's readiness names only ``acp:<slug>``. The server asks the host for the names over the
request the settings form uses, keeps them in memory and shows them to nobody but the owner.
A host without that request keeps the name made from the id.
"""

from __future__ import annotations

import functools
import logging
import secrets
from typing import TYPE_CHECKING, Any

from omnigent._fork.patches import Patch, register
from omnigent._fork.server_app import AppStores, ForkServer, ServerPart, register_server_part

if TYPE_CHECKING:
    import asyncio

    from fastapi import Request

    from omnigent.server.auth import AuthProvider
    from omnigent.server.host_registry import HostConnection, HostRegistry
    from omnigent.stores.host_store import HostStore

_logger = logging.getLogger(__name__)

# Per host, the name of each agent it listed. Kept after a disconnect.
_names: dict[str, dict[str, str]] = {}
# Per host, the connection that was asked and the ids it advertised then.
_asked: dict[str, tuple[HostConnection, frozenset[str]]] = {}
# Held so that a running request is not collected.
_requests: set[asyncio.Task[None]] = set()
_registry: HostRegistry | None = None


def use_registry(registry: HostRegistry) -> None:
    """Remember where the hosts are connected, before any of them connects."""
    global _registry
    _registry = registry


def record(host_id: str, agents: object) -> None:
    """Remember the names in a host's list of ACP agents.

    :param agents: The ``agents`` of an ``acp_agents`` reply. A built-in is not editable and
        is left out: the web names it.
    """
    if isinstance(agents, list):
        _names[host_id] = {
            str(agent["id"]): str(agent["name"])
            for agent in agents
            if isinstance(agent, dict) and agent.get("editable") and agent.get("name")
        }


def learn(connection: HostConnection) -> None:
    """Ask the host of *connection* for its names when it advertises an agent it was not asked
    about. Returns at once: the caller reads the host's frames, the reply among them.
    """
    import asyncio

    from omnigent._fork.host_frames import CAP_ACP_AGENTS
    from omnigent.server.fork_picker_agents import advertised_acp_slugs

    hello = connection.hello
    slugs = frozenset(advertised_acp_slugs(hello.configured_harnesses))
    if _registry is None or CAP_ACP_AGENTS not in hello.capabilities or not slugs:
        return
    asked = _asked.get(connection.host_id)
    if asked is not None and asked[0] is connection and slugs <= asked[1]:
        return
    _asked[connection.host_id] = (connection, slugs)
    task = asyncio.create_task(_ask(_registry, connection))
    _requests.add(task)
    task.add_done_callback(_requests.discard)


async def _ask(registry: HostRegistry, connection: HostConnection) -> None:
    from omnigent._fork.host_frames import HostAcpAgentsFrame
    from omnigent._fork.host_routes import _HARNESS_REPORT_TIMEOUT_S
    from omnigent.server.routes.hosts import proxy_host_rpc

    request_id = secrets.token_hex(8)
    try:
        result = await proxy_host_rpc(
            host_registry=registry,
            host_conn=connection,
            request_id=request_id,
            pending=connection.pending_harness_reports,
            frame=HostAcpAgentsFrame(request_id, "list"),
            timeout_s=_HARNESS_REPORT_TIMEOUT_S,
            action="send its ACP agent names",
        )
    except Exception:
        _asked.pop(connection.host_id, None)
        _logger.warning("Reading a host's ACP agent names failed", exc_info=True)
        return
    record(connection.host_id, result.get("agents"))


def catalog_rows(
    host_store: HostStore, user_id: str | None, listed: set[object], acp: dict[str, Any] | None
) -> list[dict[str, object]]:
    """Return catalog rows for the named agents on the hosts of *user_id*. Blocking.

    :param listed: Ids the server's own catalog has, which keep their names.
    :param acp: The capabilities that an ``acp:`` row declares.
    """
    from omnigent.server.auth import RESERVED_USER_LOCAL

    rows: dict[str, dict[str, object]] = {}
    hosts = host_store.list_hosts(user_id or RESERVED_USER_LOCAL)
    # An online host's name wins where two hosts name one id differently.
    for host in sorted(hosts, key=lambda host: (host.status != "online", host.host_id)):
        for slug, name in _names.get(host.host_id, {}).items():
            harness = f"acp:{slug}"
            # ``omni setup`` sends no list: readiness alone says that an agent is gone.
            ready = host.configured_harnesses
            if harness not in listed and (ready is None or harness in ready):
                row: dict[str, object] = {"id": harness, "label": name}
                if acp is not None:
                    row["capabilities"] = acp
                rows.setdefault(harness, row)
    return list(rows.values())


def wrap_harnesses_router(original: Any) -> Any:
    """Add to ``GET /v1/harnesses`` the named agents of the caller's own hosts."""

    @functools.wraps(original)
    def create_harnesses_router(*, auth_provider: AuthProvider | None = None) -> Any:
        import asyncio

        from omnigent.harness_plugins import harness_capabilities
        from omnigent.server.routes._auth_helpers import require_user

        router = original(auth_provider=auth_provider)
        route = next(r for r in router.routes if r.endpoint.__name__ == "list_harnesses")
        list_harnesses = route.endpoint

        @functools.wraps(list_harnesses)
        async def list_named(request: Request) -> dict[str, Any]:
            body = await list_harnesses(request=request)
            host_store = getattr(request.app.state, "host_store", None)
            # Nothing to add, and no query, until some host has named an agent.
            if host_store is None or not _names:
                return body
            acp = harness_capabilities().get("acp")
            rows = await asyncio.to_thread(
                catalog_rows,
                host_store,
                require_user(request, auth_provider),
                {row["id"] for row in body["data"]},
                acp.as_dict() if acp is not None else None,
            )
            return {**body, "data": [*body["data"], *rows]}

        # ``include_router`` builds the served routes from these.
        route.endpoint = list_named
        return router

    return create_harnesses_router


def _install(server: ForkServer, app: Any, stores: AppStores) -> None:  # noqa: ARG001
    use_registry(stores.host_registry)


async def _learn_host_names(connection: Any | None) -> None:
    if connection is not None:
        learn(connection)


register_server_part(
    ServerPart("acp agent names", 51, install=_install, seed_host_agents=_learn_host_names)
)
register(
    Patch(
        "omnigent.server.routes.harnesses",
        "create_harnesses_router",
        lambda original, _module: wrap_harnesses_router(original),
        "c871bbd958ae6dc6",
        "a person sees the names that their own hosts give ACP agents",
    )
)
