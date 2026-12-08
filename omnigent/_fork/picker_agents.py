"""Wrappers seeding the Copilot and host-advertised ACP picker agents."""

from __future__ import annotations

from typing import Any

from omnigent._fork.patches import Patch, register


def _default_acp_agents(original: Any, module: Any) -> Any:
    from omnigent.server import fork_picker_agents

    return fork_picker_agents.wrap_ensure_default_acp_agents(original, module)


def _host_tunnel_router(original: Any, module: Any) -> Any:
    from omnigent.server import fork_picker_agents

    return fork_picker_agents.wrap_create_host_tunnel_router(original, module)


def _hosts_router(original: Any, module: Any) -> Any:
    from omnigent.server import fork_acp_model_options

    return fork_acp_model_options.wrap_create_hosts_router(original, module)


register(
    Patch(
        "omnigent.server.routes.hosts",
        "create_hosts_router",
        _hosts_router,
        "5a4ac0ce6bfbccbd",
        "add an ACP model-options route that keeps the acp:<slug> agent key",
    )
)
register(
    Patch(
        "omnigent.server.app",
        "_ensure_default_acp_agents",
        _default_acp_agents,
        "6361f2f131430df4",
        "seed a Copilot picker agent beside the ACP rows",
    )
)
register(
    Patch(
        "omnigent.server.routes.host_tunnel",
        "create_host_tunnel_router",
        _host_tunnel_router,
        "906016d6ebba2312",
        "seed picker agents for acp:<slug> readiness keys a host advertises",
    )
)
