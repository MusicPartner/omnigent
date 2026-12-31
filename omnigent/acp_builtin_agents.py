"""Which built-in ACP agent a configured entry is: the program it starts decides, not its name.

The rule, for every agent in :data:`BUILTIN_ACP_AGENTS`:

- An entry that starts the built-in's program to the same effect, with no settings of its own,
  *is* the built-in entry, whatever a person called it. The host shows one of it, under the
  built-in's id; the config keeps every entry.
- An entry for the same program with other arguments or its own settings is a variant. It stays
  visible under the person's name, with the id ``acp:<built-in>--<name>``. An id made from a
  name never has two dashes in a row, so such an id proves that a host looked at the command.
  Everything that belongs to the program (policy hook, effort, connection, install and version
  state) finds the variant by its id.
- An entry *named* after the built-in that starts its program sets up the built-in entry
  itself, as it always did.
- A command that has a package runner fetch the built-in's npm package starts its program too,
  as a variant. It is refused before a start: its version cannot be asked without the download.
- Any other ACP agent is generic and keeps the id of its name. It cannot use a built-in's id.

The host alone knows the command, so it alone assigns ids
(``omnigent/_fork/acp_identity.py``). Everyone else asks :func:`builtin_acp_harness`.
"""

from __future__ import annotations

import re
from typing import NamedTuple

from omnigent import _platform
from omnigent.native.shell import split_command

_PREFIX = "acp:"
_STARTED_BY_WINDOWS = (".exe", ".cmd", ".bat")
# A command that starts with a drive or a network share is a Windows host's, wherever it is read.
_WINDOWS_PATH = re.compile(r"\s*[\"']?(?:[a-z]:[\\/]|\\\\)", re.IGNORECASE)
VARIANT_SEPARATOR = "--"
# Each with its commands that fetch a package: ``npm run copilot`` starts a project's script.
_PACKAGE_RUNNERS: dict[str, tuple[str, ...]] = {
    "npx": (),
    "npm": ("exec", "x"),
    "pnpx": (),
    "pnpm": ("dlx",),
    "yarn": ("dlx",),
    "bunx": (),
    "bun": ("x",),
}
# Not a harness id: in a host's readiness map it says that ``acp`` is ready only through a
# built-in agent, and that the host's config lists none.
NO_CONFIGURED_AGENT_KEY = "no-configured-agent:acp"
# The server and the web ignore a longer slug.
MAX_ACP_SLUG_LENGTH = 48
_SLUG_PATTERN = re.compile(r"[a-z0-9]+(?:--?[a-z0-9]+)*")


class UnnamedAcp(str):
    """The harness id ``acp`` of an agent that leaves the choice to the host's config."""


class BuiltinAcpAgent(NamedTuple):
    """An ACP agent the host offers without a config entry.

    :ivar slug: The id after ``acp:``, e.g. ``"copilot-cli"``.
    :ivar program: The program's name without a folder or extension, e.g. ``"copilot"``.
    :ivar args: The arguments the built-in entry starts it with, e.g. ``("--acp",)``.
    :ivar package: The npm package that brings the program, e.g. ``"@github/copilot"``.
    :ivar default_args: Arguments that only repeat a default, e.g. ``("--stdio",)``.
    """

    slug: str
    program: str
    args: tuple[str, ...]
    package: str
    default_args: tuple[str, ...] = ()

    def is_started_by(self, args: tuple[str, ...]) -> bool:
        """Whether *args* start the program to the same effect as the built-in entry."""
        return tuple(arg for arg in args if arg not in self.default_args) == self.args

    def is_fetched_by(self, runner: str, args: tuple[str, ...]) -> bool:
        """Whether *args* of a package *runner* name the package, as in ``-y @github/copilot``.

        ``npx copilot`` starts the program too, from a package of that name or a local copy.
        Behind the first word, ``copilot`` can be an argument of another agent.
        """
        args = tuple(arg.strip("\"'") for arg in args)
        named = re.compile(rf"(.*[=:][\"']?)?{re.escape(self.package)}(@.*)?", re.IGNORECASE)
        words = [arg.lower() for arg in args if not arg.startswith("-")]
        if commands := _PACKAGE_RUNNERS[runner]:
            words = words[1:] if words[:1] and words[0] in commands else []
        first = "".join(words[:1]).partition("@")[0]
        return first == self.program or any(map(named.fullmatch, args))


# ``--no-auto-update`` is not a default: the CLI then runs another version than the built-in.
COPILOT_CLI = BuiltinAcpAgent(
    "copilot-cli", "copilot", ("--acp",), "@github/copilot", ("--stdio",)
)
BUILTIN_ACP_AGENTS = (COPILOT_CLI,)


def is_acp_slug(slug: str) -> bool:
    """Whether *slug* has the shape and length of an id a host assigns."""
    return len(slug) <= MAX_ACP_SLUG_LENGTH and _SLUG_PATTERN.fullmatch(slug) is not None


def _program_and_args(command: str) -> tuple[str, tuple[str, ...]] | None:
    """Return the name of the program in *command*, without folder or extension, and the rest."""
    try:
        windows = _platform.IS_WINDOWS or _WINDOWS_PATH.match(command) is not None
        argv = split_command(command, windows=windows)
    except ValueError:
        return None
    if not argv:
        return None
    name = argv[0].strip("\"'").replace("\\", "/").rsplit("/", 1)[-1].lower()
    for extension in _STARTED_BY_WINDOWS:
        name = name.removesuffix(extension)
    return name, tuple(argv[1:])


def builtin_fetched_by(command: str) -> BuiltinAcpAgent | None:
    """Return the built-in agent whose package *command* has a package runner fetch and start.

    :param command: A command line, e.g. ``"npx @github/copilot@1.0.129 --acp"``.
    """
    name, args = _program_and_args(command) or ("", ())
    if name not in _PACKAGE_RUNNERS:
        return None
    return next((agent for agent in BUILTIN_ACP_AGENTS if agent.is_fetched_by(name, args)), None)


def builtin_started_by(command: str) -> tuple[BuiltinAcpAgent, tuple[str, ...]] | None:
    """Return the built-in agent whose program *command* starts, and the command's arguments.

    :param command: A command line, e.g. ``'"C:/Program Files/gh/copilot.cmd" --acp'``.
    """
    name, args = _program_and_args(command) or ("", ())
    agent = next((agent for agent in BUILTIN_ACP_AGENTS if agent.program == name), None)
    agent = agent or builtin_fetched_by(command)
    return (agent, args) if agent else None


def builtin_acp_harness(harness: str | None) -> str | None:
    """Return the id of the built-in agent *harness* is or is a variant of, else ``None``.

    :param harness: A harness id, e.g. ``"acp:copilot-cli--review"``.
    """
    for agent in BUILTIN_ACP_AGENTS:
        built_in = f"{_PREFIX}{agent.slug}"
        if harness == built_in or (harness or "").startswith(f"{built_in}{VARIANT_SEPARATOR}"):
            return built_in
    return None
