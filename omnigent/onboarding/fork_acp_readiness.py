"""Whether an ACP agent's program is on this host, for any ``acp:<slug>``.

Registered through ``omnigent/_fork/acp_readiness.py`` for the readiness map and the launch
check. The version report looks the program up here too, so the three always agree.
"""

from __future__ import annotations

import logging
import os
import shutil
from pathlib import Path

from omnigent import _platform
from omnigent._platform import resolve_cli_binary
from omnigent.harness_availability import HARNESS_BINARY_MISSING, HarnessAvailability
from omnigent.native.shell import split_command
from omnigent.onboarding import acp_auth, harness_install, provider_config

_logger = logging.getLogger(__name__)

ACP_PREFIX = "acp:"
# VS Code puts a launcher named copilot here; it only starts a CLI installed elsewhere.
_VSCODE_LAUNCHER_DIR = "copilot-shim"
# The config file and reason last logged; the readiness checks repeat every few seconds.
_logged: tuple[tuple[str, int, int] | None, str] | None = None


def read_acp_agents() -> dict[str, acp_auth.AcpAgentEntry] | None:
    """Return the configured agents by harness id, or ``None`` when the block is unreadable."""
    global _logged
    try:
        return {f"{ACP_PREFIX}{agent.slug}": agent for agent in acp_auth.acp_agents()}
    except ValueError as exc:
        # After the colon a message can quote the entry, which may hold a secret.
        reason = str(exc).partition(":")[0]
        seen = (harness_install._binary_signature(provider_config._config_path()), reason)
        if seen != _logged:
            _logged = seen
            _logger.warning("The ACP agents in the config cannot be read: %s", reason)
        return None


def which_program(name: str, path: str | None = None) -> str | None:
    """Look *name* up on ``PATH``, or on *path*, past VS Code's launcher."""
    found = shutil.which(name) if path is None else shutil.which(name, path=path)
    if found is None or Path(found).parent.name.lower() != _VSCODE_LAUNCHER_DIR:
        return found
    search = os.environ.get("PATH", os.defpath) if path is None else path
    folders = [f for f in search.split(os.pathsep) if Path(f).name.lower() != _VSCODE_LAUNCHER_DIR]
    return shutil.which(name, path=os.pathsep.join(folders))


def acp_program(command: str) -> str | None:
    """Return the installed program an agent's *command* starts, or ``None``."""
    try:
        argv = split_command(command, windows=_platform.IS_WINDOWS)
    except ValueError:
        return None
    return resolve_cli_binary(argv[0], which=which_program) if argv else None


def acp_availability(harness: str) -> HarnessAvailability:
    """Return whether the agent behind ``acp:<slug>`` can start here.

    An agent the config does not list is a built-in one when it has an install spec.

    :returns: ``True``, ``"binary-missing"``, or ``False`` when it is not configured.
    """
    agents = read_acp_agents()
    if agents is None:
        return False
    if agent := agents.get(harness):
        program = acp_program(agent.command)
    elif harness_install.harness_install_spec(harness) is not None:
        program = harness_install.harness_cli_binary(harness)
    else:
        return False
    return program is not None or HARNESS_BINARY_MISSING
