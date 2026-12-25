"""Picker agents of the ACP agents hosts advertise, and their models."""

from __future__ import annotations

from typing import Any

from omnigent._fork.patches import Patch, register
from omnigent._fork.server_app import AppStores, ForkServer, ServerPart, register_server_part


def _acp_model_options_route(server: ForkServer, app: Any, stores: AppStores) -> None:  # noqa: ARG001
    if stores.host_store is None:
        return
    from omnigent.server import fork_acp_model_options
    from omnigent.server.routes import hosts

    app.include_router(
        fork_acp_model_options.build_router(
            hosts,
            host_registry=stores.host_registry,
            host_store=stores.host_store,
            auth_provider=stores.auth_provider,
        ),
        prefix="/v1",
        tags=["hosts"],
    )


async def _seed_host_agents(connection: Any | None) -> None:
    from omnigent.server import fork_picker_agents

    await fork_picker_agents.seed_for_connection(connection)


register_server_part(
    ServerPart(
        "host agents",
        50,
        install=_acp_model_options_route,
        seed_host_agents=_seed_host_agents,
    )
)


def _default_agents(original: Any, module: Any) -> Any:
    from omnigent.server import fork_picker_agents

    return fork_picker_agents.wrap_ensure_default_agents(original, module)


register(
    Patch(
        "omnigent.server.app",
        "_ensure_default_agents",
        _default_agents,
        "6c71071dbc6aa4e8",
        "keep the stores for host-advertised agents and hide the old headless Copilot row",
    )
)
