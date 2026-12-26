"""Which built-in ACP agent a configured entry is: the program it starts decides, not its name.

The rule, for every agent in :data:`BUILTIN_ACP_AGENTS`:

- An entry that starts the built-in's program with the built-in's arguments *is* the built-in
  entry, whatever a person called it. The host has one of it, under the built-in's id.
- An entry for the same program with other arguments is a variant. It stays visible under the
  person's name, with the id ``acp:<built-in>-<name>``, so everything that belongs to the
  program (policy hook, effort, connection, install and version state) finds it by its id.
- Any other ACP agent is generic and keeps the id of its name. It cannot use a built-in's id.

The host alone knows the command, so it alone assigns ids
(``omnigent/_fork/acp_identity.py``). Everyone else asks :func:`builtin_acp_harness`.
"""

from __future__ import annotations

from typing import NamedTuple

from omnigent import _platform
from omnigent.native.shell import split_command

_PREFIX = "acp:"
_STARTED_BY_WINDOWS = (".exe", ".cmd", ".bat")


class BuiltinAcpAgent(NamedTuple):
    """An ACP agent the host offers without a config entry.

    :ivar slug: The id after ``acp:``, e.g. ``"copilot-cli"``.
    :ivar program: The program's name without a folder or extension, e.g. ``"copilot"``.
    :ivar args: The arguments the built-in entry starts it with, e.g. ``("--acp",)``.
    """

    slug: str
    program: str
    args: tuple[str, ...]


COPILOT_CLI = BuiltinAcpAgent("copilot-cli", "copilot", ("--acp",))
BUILTIN_ACP_AGENTS = (COPILOT_CLI,)


def builtin_started_by(command: str) -> tuple[BuiltinAcpAgent, tuple[str, ...]] | None:
    """Return the built-in agent whose program *command* starts, and the command's arguments.

    :param command: A command line, e.g. ``'"C:/Program Files/gh/copilot.cmd" --acp'``.
    """
    try:
        argv = split_command(command, windows=_platform.IS_WINDOWS)
    except ValueError:
        return None
    if not argv:
        return None
    name = argv[0].strip("\"'").replace("\\", "/").rsplit("/", 1)[-1].lower()
    for extension in _STARTED_BY_WINDOWS:
        name = name.removesuffix(extension)
    agent = next((agent for agent in BUILTIN_ACP_AGENTS if agent.program == name), None)
    return (agent, tuple(argv[1:])) if agent else None


def builtin_acp_harness(harness: str | None) -> str | None:
    """Return the id of the built-in agent *harness* is or is a variant of, else ``None``.

    :param harness: A harness id, e.g. ``"acp:copilot-cli-review"``.
    """
    for agent in BUILTIN_ACP_AGENTS:
        built_in = f"{_PREFIX}{agent.slug}"
        if harness == built_in or (harness or "").startswith(f"{built_in}-"):
            return built_in
    return None
