"""The program an ACP agent starts on this host, for any ``acp:<slug>``.

Registered through ``omnigent/_fork/acp_readiness.py`` for the readiness map and the launch
check, and through ``omnigent/_fork/windows_launch.py`` for the start itself. The version
report looks the program up here too, so "ready" means "can start".
"""

from __future__ import annotations

import dataclasses
import logging
import os
import re
import shutil
from pathlib import Path
from typing import NamedTuple

from omnigent import _platform
from omnigent._platform import resolve_cli_binary
from omnigent.acp_builtin_agents import COPILOT_CLI, builtin_acp_harness
from omnigent.harness_availability import (
    HARNESS_BINARY_MISSING,
    HARNESS_CLI_UNRESPONSIVE,
    HarnessAvailability,
)
from omnigent.harness_install_spec import HarnessInstallSpec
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
# Package runners, interpreters and shells, also with a version (``python3.12``).
_RUNNER = re.compile(
    r"(npx|npm|pnpm|pnpx|yarn|bunx?|node|deno|tsx|uvx?|pipx?|pythonw?|pypy|py|ruby|java|dotnet"
    r"|docker|podman|cmd|powershell|pwsh|(ba|da|z|fi)?sh|env|wsl|sudo|gh|mise|perl|php)[\d.]*"
)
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


def _bad_entry() -> str:
    """Name the entry and setting that make the block unreadable, as Settings does."""
    from omnigent.onboarding.fork_acp_agents import AcpAgentRefused, listed_acp_agents

    try:
        listed_acp_agents()
    except AcpAgentRefused as refused:
        return str(refused)
    return "the ACP agents in that host's config cannot be read"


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

    :raises ValueError: when the command cannot be split, its program is a relative path, or
        its program is a batch file and cmd.exe would change an argument or run part of it.
    """
    argv = split_command(command, windows=_platform.IS_WINDOWS)
    if argv and os.path.dirname(argv[0]) and not Path(argv[0]).root:
        # The host and the session look it up in different folders, and the session's is the
        # workspace.
        raise ValueError("its program is a relative path; use a full path or a name on PATH")
    if argv and argv[0] == COPILOT_CLI.program:
        # The one that the terminal starts, which a variable can name.
        program = harness_install.harness_cli_binary(f"{ACP_PREFIX}{COPILOT_CLI.slug}")
    else:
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


class AcpStart(NamedTuple):
    """Whether an agent can start here, its program, and why not in words for the user."""

    state: HarnessAvailability
    program: str | None = None
    reason: str | None = None


def acp_start(harness: str) -> AcpStart:
    """Check the agent behind ``acp:<slug>``, configured or built in.

    The state is ``True``, ``"binary-missing"``, or ``False`` when the agent is not configured
    or its command cannot be started as written. The Copilot CLI can also be too old, or not
    report its version in time, like a terminal's program.
    """
    from omnigent.onboarding.fork_harness_state import fetched_sentence, program_state

    agents = read_acp_agents()
    if agents is None:
        return AcpStart(False, reason=_bad_entry())
    slug = harness.removeprefix(ACP_PREFIX)
    built_in = harness_install.harness_install_spec(harness)
    # Also a built-in agent without an entry, and an id an entry had before.
    agent = acp_auth.resolve_acp_agent(slug)
    named = [a.name for a in agents.values() if acp_auth.slugify(a.name) == slug]
    if agent is None and built_in and named:
        # The entry had this id before its program decided it (``_fork/acp_identity.py``).
        return AcpStart(
            False,
            reason=f"the entry {named[0]!r} in that host's config starts another program, "
            f"and earlier chats on {harness} ran it. Rename the entry to use {harness}, or "
            "pick the entry itself in a new chat",
        )
    program_key = builtin_acp_harness(harness)
    if agent is None and program_key:
        state, reason = program_state(program_key, None)
        return AcpStart(state, reason=reason)
    if agent is None:
        return AcpStart(HARNESS_BINARY_MISSING if built_in else False)
    try:
        program = acp_program(agent.command)
    except ValueError as exc:
        _log_once(f"The ACP agent {agent.name!r} cannot start: {exc}")
        return AcpStart(False, reason=str(exc))
    if reason := fetched_sentence(agent.command):
        return AcpStart(False, program, reason)
    own = split_command(agent.command, windows=_platform.IS_WINDOWS)[0]
    if program is None and program_key and own != COPILOT_CLI.program:
        return AcpStart(
            HARNESS_BINARY_MISSING,
            reason=f"{agent.name} was not found: its entry in that host's config names {own}. "
            "Correct the command of the entry.",
        )
    if program_key and not (program and starts_another_program(program)):
        state, reason = program_state(program_key, program)
        return AcpStart(state, program, reason)
    if program is None:
        missing = None if built_in else "its program is not installed on that host"
        return AcpStart(HARNESS_BINARY_MISSING, reason=missing)
    return AcpStart(True, program)


def acp_availability(harness: str) -> HarnessAvailability:
    """Return the state of :func:`acp_start`."""
    return acp_start(harness).state


def can_start(state: HarnessAvailability) -> bool:
    """Whether a start is tried in *state*; a slow program may be fine, as for a terminal."""
    return state is True or state == HARNESS_CLI_UNRESPONSIVE


def missing_acp_program(harness: str) -> HarnessInstallSpec | None:
    """Return what to install before ``acp:<slug>`` can start, or ``None`` when it can.

    An agent this host does not know also returns ``None``: a sub-agent's spec can hold its
    command, and this check sees only the id.
    """
    start = acp_start(harness)
    if can_start(start.state):
        return None
    if built_in := harness_install.harness_install_spec(harness):
        if start.program is None:
            return built_in
        # Installed, but too old: the refusal says that, not how to install it.
        reason = (start.reason or "").removesuffix(".")
        return dataclasses.replace(built_in, install_hint=reason)
    if start.reason is None:
        return None
    return HarnessInstallSpec(harness, harness, None, install_hint=start.reason)


def starts_another_program(program: str) -> bool:
    """Whether *program* only runs the agent its arguments name, so its version is not theirs."""
    return _RUNNER.fullmatch(Path(program).stem.lower()) is not None
