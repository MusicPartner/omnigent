"""The program an ACP agent starts on this host, for any ``acp:<slug>``.

Registered through ``omnigent/_fork/acp_readiness.py`` for the readiness map and the launch
check, and through ``omnigent/_fork/windows_launch.py`` for the start itself. The version
report looks the program up here too, so "ready" means "can start".
"""

from __future__ import annotations

import logging
import os
import re
import shutil
from pathlib import Path

from omnigent import _platform
from omnigent._platform import resolve_cli_binary
from omnigent.harness_availability import HARNESS_BINARY_MISSING, HarnessAvailability
from omnigent.native.shell import split_command
from omnigent.onboarding import acp_auth, harness_install, provider_config
from omnigent.windows_exec import is_batch_file

_logger = logging.getLogger(__name__)

ACP_PREFIX = "acp:"
# VS Code puts a launcher named copilot here; it only starts a CLI installed elsewhere.
_VSCODE_LAUNCHER_DIR = "copilot-shim"
_STARTED_BY_WINDOWS = frozenset({".exe", ".com", ".cmd", ".bat"})
# What cmd.exe acts on in a batch file's command line. Parentheses only count without a space:
# Python quotes an argument that has one, as in ``C:\Program Files (x86)``.
_CHANGED_BY_CMD = re.compile(r'["%!^&|<>\r\n]|^[^ \t]*[()][^ \t]*$')
# Config file versions and reasons already logged; the readiness checks repeat every few seconds.
_logged: set[tuple[tuple[str, int, int] | None, str]] = set()


def _log_once(reason: str) -> None:
    """Log why ACP agents cannot be used, once per change of the config file."""
    seen = (harness_install._binary_signature(provider_config._config_path()), reason)
    if seen not in _logged:
        _logged.add(seen)
        _logger.warning("%s", reason)


def read_acp_agents() -> dict[str, acp_auth.AcpAgentEntry] | None:
    """Return the configured agents by harness id, or ``None`` when the block is unreadable."""
    try:
        return {f"{ACP_PREFIX}{agent.slug}": agent for agent in acp_auth.acp_agents()}
    except ValueError as exc:
        # After the colon a message can quote the entry, which may hold a secret.
        reason = str(exc).partition(":")[0]
        _log_once(f"The ACP agents in the config cannot be read: {reason}")
        return None


def which_program(name: str, path: str | None = None) -> str | None:
    """Look *name* up on ``PATH``, or on *path*.

    Skips VS Code's launcher, and relative folders: those are in the workspace.
    """
    search = os.environ.get("PATH", os.defpath) if path is None else path
    folders = [
        folder
        for folder in search.split(os.pathsep)
        if os.path.isabs(folder) and Path(folder).name.lower() != _VSCODE_LAUNCHER_DIR
    ]
    return shutil.which(name, path=os.pathsep.join(folders))


def resolve_acp_command(command: str) -> tuple[list[str], str | None]:
    """Return the argv that starts an agent's *command*, and its program if it is installed.

    A name the system would not find itself (a ``.cmd``, or a program in an install folder off
    ``PATH``) becomes the full path. A path, a full file name or a missing program stays.

    :raises ValueError: when the command cannot be split, or its program is a batch file and
        cmd.exe would change an argument or run part of it as a command.
    """
    argv = split_command(command, windows=_platform.IS_WINDOWS)
    program = resolve_cli_binary(argv[0], which=which_program) if argv else None
    # PATHEXT can also list scripts (``.JS``, ``.PY``), which only a shell can start.
    if program is None or (
        _platform.IS_WINDOWS and Path(program).suffix.lower() not in _STARTED_BY_WINDOWS
    ):
        return argv, None
    if is_batch_file(program) and any(map(_CHANGED_BY_CMD.search, [program, *argv[1:]])):
        raise ValueError(
            "its program is a batch file, and cmd.exe would change the characters "
            '" % ! ^ & | < > ( ) in its path or arguments'
        )
    same_name = Path(program).name.lower() == Path(argv[0]).name.lower()
    if not same_name or shutil.which(argv[0]) != program:
        argv[0] = program
    return argv, program


def acp_program(command: str) -> str | None:
    """Return the installed program an agent's *command* starts, or ``None``.

    :raises ValueError: as :func:`resolve_acp_command`.
    """
    return resolve_acp_command(command)[1]


def acp_availability(harness: str) -> HarnessAvailability:
    """Return whether the agent behind ``acp:<slug>`` can start here.

    An agent the config does not list is a built-in one when it has an install spec.

    :returns: ``True``, ``"binary-missing"``, or ``False`` when it is not configured or its
        command cannot be started as written.
    """
    agents = read_acp_agents()
    if agents is None:
        return False
    if agent := agents.get(harness):
        try:
            program = acp_program(agent.command)
        except ValueError as exc:
            _log_once(f"The ACP agent {agent.name!r} cannot start: {exc}")
            return False
    elif harness_install.harness_install_spec(harness) is not None:
        program = harness_install.harness_cli_binary(harness)
    else:
        return False
    return program is not None or HARNESS_BINARY_MISSING
