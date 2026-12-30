"""Which ACP agent is the Copilot CLI, and the switch that turns its telemetry off.

The Copilot harness, the policy hook and outbound privacy each act on that agent; none of
them imports another for it.
"""

from __future__ import annotations

import os
from collections.abc import Iterable
from typing import Any

from omnigent.acp_builtin_agents import COPILOT_CLI, builtin_started_by

COPILOT_PRIVACY_ENV = {"COPILOT_TELEMETRY_DISABLED": "true"}
# On an ACP executor: the MCP servers that a person turned off when its CLI started.
SWITCHED_OFF_ATTR = "_omnigent_copilot_servers_off"


def is_copilot_command(command: str) -> bool:
    """Whether *command* launches the Copilot CLI, e.g. ``copilot --acp``."""
    start = builtin_started_by(command)
    return start is not None and start[0] is COPILOT_CLI


def disable_server_args(names: Iterable[str]) -> list[str]:
    """The arguments that start the Copilot CLI without the MCP servers *names*."""
    return [arg for name in names for arg in ("--disable-mcp-server", name)]


def keep_copilot_home(env: dict[str, str]) -> None:
    """Let the CLI started with *env* use the login and settings that Omnigent reads here."""
    if home := os.environ.get("COPILOT_HOME"):
        env.setdefault("COPILOT_HOME", home)


def drives_copilot_cli(executor: Any) -> bool:
    """Whether an ACP *executor*'s agent is the Copilot CLI.

    Read without a default: a renamed field must fail the launch, since a session taken for
    another agent runs without its route, policy hook and privacy switch.
    """
    return is_copilot_command(executor._config.command)
