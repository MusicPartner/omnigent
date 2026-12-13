"""Wrapper seeding the Copilot picker agent; host-advertised agents hang on the server seam."""

from __future__ import annotations

from typing import Any

from omnigent._fork.patches import Patch, register


def _default_acp_agents(original: Any, module: Any) -> Any:
    from omnigent.server import fork_picker_agents

    return fork_picker_agents.wrap_ensure_default_acp_agents(original, module)


register(
    Patch(
        "omnigent.server.app",
        "_ensure_default_acp_agents",
        _default_acp_agents,
        "6361f2f131430df4",
        "seed a Copilot picker agent beside the ACP rows",
    )
)
