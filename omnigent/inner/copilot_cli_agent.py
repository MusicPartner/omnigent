"""Which ACP agent is the Copilot CLI, and the switch that turns its telemetry off.

The Copilot harness, the policy hook and outbound privacy each act on that agent; none of
them imports another for it.
"""

from __future__ import annotations

import os
import shlex
from typing import Any

COPILOT_PRIVACY_ENV = {"COPILOT_TELEMETRY_DISABLED": "true"}


def is_copilot_command(command: str) -> bool:
    """Whether *command* launches the Copilot CLI, e.g. ``copilot --acp``."""
    try:
        argv = shlex.split(command, posix=os.name != "nt")
    except ValueError:
        return False
    if not argv:
        return False
    name = argv[0].strip("\"'").replace("\\", "/").rsplit("/", 1)[-1].lower()
    return name in ("copilot", "copilot.exe", "copilot.cmd", "copilot.bat")


def drives_copilot_cli(executor: Any) -> bool:
    """Whether an ACP *executor*'s agent is the Copilot CLI.

    Read without a default: a renamed field must fail the launch, since a session taken for
    another agent runs without its route, policy hook and privacy switch.
    """
    return is_copilot_command(executor._config.command)
