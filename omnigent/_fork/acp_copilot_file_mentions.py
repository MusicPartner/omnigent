"""Copilot CLI ACP agents open ``@``-mentioned workspace files without a config opt-in (fork).

Upstream defaults ``workspace_file_mentions`` to off for every configured ACP agent.
Copilot CLI (``copilot --acp``) reads an ``[Attached: <path>]`` marker sent as prompt
text with its own file view tool, so the fork turns the flag on for it. An explicit
``workspace_file_mentions`` value in the agent's config still wins.
"""

from __future__ import annotations

import functools
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from omnigent._fork.patches import Patch, register

if TYPE_CHECKING:
    from omnigent.onboarding.acp_auth import AcpAgentEntry

_FIELD = "workspace_file_mentions"


def _is_copilot(command: object) -> bool:
    from omnigent.inner.acp_copilot_policy_hook import is_copilot_command

    return isinstance(command, str) and is_copilot_command(command.strip())


def _read_agents(
    original: Callable[[dict[str, object] | None], list[AcpAgentEntry]], module: Any
) -> Callable[..., list[AcpAgentEntry]]:
    """Read a Copilot agent without the key as opted in."""

    @functools.wraps(original)
    def acp_agents(config: dict[str, object] | None = None) -> list[AcpAgentEntry]:
        cfg = module.load_config() if config is None else config
        block = cfg.get(module.ACP_CONFIG_KEY)
        if not isinstance(block, dict) or not isinstance(block.get("agents"), list):
            return original(cfg)
        agents = [
            {_FIELD: True, **raw}
            if isinstance(raw, dict) and _is_copilot(raw.get("command"))
            else raw
            for raw in block["agents"]
        ]
        return original({**cfg, module.ACP_CONFIG_KEY: {**block, "agents": agents}})

    return acp_agents


def _write_agents(
    original: Callable[[list[AcpAgentEntry]], dict[str, Any]], module: Any
) -> Callable[[list[AcpAgentEntry]], dict[str, Any]]:
    """Write only a value that differs from the default, so an opt-out survives a save."""

    @functools.wraps(original)
    def acp_agents_settings(entries: list[AcpAgentEntry]) -> dict[str, Any]:
        settings = original(entries)
        for entry, item in zip(entries, settings[module.ACP_CONFIG_KEY]["agents"], strict=True):
            if _is_copilot(entry.command):
                item.pop(_FIELD, None)
                if not entry.workspace_file_mentions:
                    item[_FIELD] = False
        return settings

    return acp_agents_settings


register(
    Patch(
        "omnigent.onboarding.acp_auth",
        "acp_agents",
        _read_agents,
        "d80e13e4154c838d",
        "Copilot CLI opens file mentions unless its config opts out",
    )
)
register(
    Patch(
        "omnigent.onboarding.acp_auth",
        "acp_agents_settings",
        _write_agents,
        "7c0690bc406181da",
        "keep a Copilot CLI agent's file-mention opt-out in the saved config",
    )
)
