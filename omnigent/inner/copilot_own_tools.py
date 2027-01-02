"""Which calls of the Copilot CLI are to Omnigent's own tools, and their name for policies.

Copilot names an MCP tool ``<server>-<tool>``, so ours are ``omnigent-<tool>``. Policies and
the server know them by the bare name. The server judges such a call by that name before the
tool runs, whatever the CLI's hook made of it.

Another MCP server can get names that start the same. Over ACP the CLI gets our server with the
session, and which one it starts when the person or the repository configured a namesake is not
documented. So the servers it knows are listed when the session opens. A call that could be to
another one, or a listing that fails, keeps Copilot's name: at worst a policy refuses our own
tool. A sub-agent's file can bring servers that no listing shows, but its calls name the agent.
"""

from __future__ import annotations

import asyncio
import functools
import logging
import re
from collections.abc import Callable, Collection, Mapping
from pathlib import Path
from typing import Any, TypeAlias

from omnigent.inner.acp_question_tool import _MCP_SERVER_NAME
from omnigent.inner.copilot_cli_agent import drives_copilot_cli
from omnigent.inner.copilot_hook_switch import read_settings, repository_folders

logger = logging.getLogger(__name__)

# The servers that a CLI (its path) knows in a folder with an environment; raises when unknown.
ListServers: TypeAlias = Callable[[str, Path, Mapping[str, str] | None], Collection[str]]

OWN_PREFIX = f"{_MCP_SERVER_NAME}-"
SUBMIT_PLAN_TOOL = "submit_plan"
# Copilot's files for a repository's servers, which it lists only for a trusted folder.
WORKSPACE_FILES = (".mcp.json", ".github/mcp.json")
# With these the command itself brings servers that a listing does not show.
_SERVER_OPTIONS = ("--additional-mcp-config", "--agent", "--config-dir", "--plugin-dir")
_ODD = re.compile(r"[^A-Za-z0-9_-]")
# Executor attributes: the environment of its last spawn if that has the policy plugin, and
# the servers its session may have.
_SPAWN_ENV_ATTR = "_omnigent_copilot_env"
_SERVERS_ATTR = "_omnigent_copilot_servers"


def own_tool_name(tool: str, offered: Collection[str]) -> str | None:
    """The bare name of Copilot's *tool* when our server offers it, else ``None``."""
    own = tool.removeprefix(OWN_PREFIX)
    return own if own != tool and own in offered else None


def note_spawn_env(executor: Any, env: Mapping[str, str] | None) -> None:
    """Remember what the CLI starts with, so that a listing reads the same configuration.

    :param env: ``None`` when it starts without the policy plugin. No call is named by a hook
        then, so its servers are not listed.
    """
    setattr(executor, _SPAWN_ENV_ATTR, None if env is None else dict(env))
    setattr(executor, _SERVERS_ATTR, None)


def look_for_namesakes(executor: Any, list_servers: ListServers) -> None:
    """List the servers of a Copilot session that opens now, while the CLI starts them."""
    if getattr(executor, _SPAWN_ENV_ATTR, None) is None:
        return
    if _offered(executor) and drives_copilot_cli(executor):
        loop = asyncio.get_running_loop()
        listing = loop.run_in_executor(None, _other_servers, executor, list_servers)
        setattr(executor, _SERVERS_ATTR, listing)


def wrap_rpc(original: Callable[..., Any], list_servers: ListServers) -> Callable[..., Any]:
    """Look for namesakes of our server whenever a session opens."""

    @functools.wraps(original)
    async def rpc(self: Any, method: str, *args: Any, **kwargs: Any) -> Any:
        if method == "session/new":
            look_for_namesakes(self, list_servers)
        return await original(self, method, *args, **kwargs)

    return rpc


def named_own_tool(executor: Any, tool: str) -> str | None:
    """The bare name of *tool* when our server offers it, also if another server may have it."""
    return own_tool_name(tool, _offered(executor))


async def own_tool(executor: Any, tool: str) -> str | None:
    """The bare name of *tool* when only our own server can have it in this ACP session.

    The caller makes sure that no sub-agent calls it.
    """
    own = named_own_tool(executor, tool)
    listing = getattr(executor, _SERVERS_ATTR, None)
    if own is None or listing is None:
        return None
    # Shielded: another call may wait for the same listing.
    servers = await asyncio.shield(listing)
    if servers is None or any(tool.startswith(f"{name}-") for name in servers):
        return None
    return own


def _offered(executor: Any) -> Collection[str]:
    relay = getattr(getattr(executor, "_mcp", None), "_relay", None)
    return relay._advertised_tool_names if relay is not None else ()


def configured_servers(executor: Any, list_servers: ListServers) -> set[str] | None:
    """The servers that Copilot itself brings to this chat; ``None`` when they are not known."""
    binary, *options = executor._argv
    if any(option.startswith(_SERVER_OPTIONS) for option in options):
        return None
    folder = Path(executor._cwd).resolve()
    try:
        return set(list_servers(binary, folder, getattr(executor, _SPAWN_ENV_ATTR, None)))
    except Exception as exc:  # noqa: BLE001 - whatever went wrong, the servers are not known
        logger.warning("Cannot list Copilot's MCP servers (%s)", type(exc).__name__)
        return None


def _other_servers(executor: Any, list_servers: ListServers) -> frozenset[str] | None:
    """The configured servers, as Copilot may spell them; ``None`` when they are not known."""
    names = configured_servers(executor, list_servers)
    if names is None:
        return None
    for up in repository_folders(Path(executor._cwd).resolve()):
        for name in WORKSPACE_FILES:
            settings = read_settings(up / name)
            if settings is None:
                return None
            names.update(settings)
            names.update(*(value for value in settings.values() if isinstance(value, dict)))
    # How Copilot replaces what a tool's name may not hold is not documented.
    return frozenset(_ODD.sub(other, name) for name in names for other in ("", "_", "-"))
