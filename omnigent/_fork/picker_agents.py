"""Picker agents of the ACP agents hosts advertise, and their models."""

from __future__ import annotations

from typing import Any

from omnigent._fork.patches import Patch, register
from omnigent._fork.server_app import AppStores, ForkServer, ServerPart, register_server_part


def _install(server: ForkServer, app: Any, stores: AppStores) -> None:  # noqa: ARG001
    if stores.host_store is None:
        return
    from omnigent.server import fork_acp_model_options, fork_picker_agents
    from omnigent.server.routes import hosts

    fork_picker_agents.use_app(app)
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
        install=_install,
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


def _agent_object(original: Any, _module: Any) -> Any:
    from omnigent.server import fork_picker_agents

    return fork_picker_agents.wrap_to_agent_object(original)


register(
    Patch(
        "omnigent.server.routes.builtin_agents",
        "_to_agent_object",
        _agent_object,
        "f2fdfe1f2fcabda9",
        "open a saved default on an agent's former id as that agent",
    )
)


def _agents_router(original: Any, _module: Any) -> Any:
    from omnigent.server import fork_picker_agents

    return fork_picker_agents.wrap_agents_router(original)


register(
    Patch(
        "omnigent.server.routes.builtin_agents",
        "create_builtin_agents_router",
        _agents_router,
        "4d27cf198aefc897",
        "a person is not shown the agents of other people's hosts",
    )
)


def _add_agent(original: Any, _module: Any) -> Any:
    from omnigent.server import fork_picker_agents

    return fork_picker_agents.wrap_add_agent(original)


register(
    Patch(
        "omnigent.factory.identity_placement",
        "PlacementChoices._add_agent",
        _add_agent,
        "54fd91e13a97d97e",
        "a project role is not offered the agents of other people's hosts",
    )
)
