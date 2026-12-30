"""The MCP servers that a repository brings, for Copilot without a terminal.

Copilot's terminal reads ``.mcp.json`` and ``.github/mcp.json`` of a trusted folder, as Claude
Code and Codex read theirs. An SDK or ACP session does not trust the folder: trust would also
let the repository's hooks in, which can change a call after the policies judged it. So Omnigent
reads the files and gives only the servers to the session, which forgets them when it ends.
Every call to their tools still reaches the policies and the approval cards.
"""

from __future__ import annotations

import functools
import inspect
import logging
import os
import re
from collections.abc import Callable, Collection, Iterator, Mapping
from pathlib import Path
from typing import Any

from omnigent._fork.patches import Patch, register
from omnigent.inner.copilot_cli_agent import SWITCHED_OFF_ATTR, drives_copilot_cli
from omnigent.runtime.launch_contributions import (
    LaunchContribution,
    LaunchContributor,
    LaunchRequest,
    LaunchStage,
    register_launch_contributor,
)

logger = logging.getLogger(__name__)

# Set when the agent's file says ``skills: none``, which upstream does not tell an ACP worker.
NO_SKILLS_ENV = "HARNESS_ACP_WITHOUT_SKILLS"
# Values of Omnigent and of a connection, which a repository's file must not send anywhere.
_NOT_FOR_REPOSITORIES = ("HARNESS_", "OMNIGENT_", "COPILOT_PROVIDER_")
_START_TIMEOUT_S = 30.0
_ALL_TOOLS = ["*"]
# On an ACP executor: whether a session was asked for with them, or did not open with them.
_GIVEN_ATTR = "_omnigent_repository_servers"
_GIVEN, _REFUSED = "given", "refused"


def repository_servers(cwd: str, env: Mapping[str, str]) -> dict[str, dict[str, Any]]:
    """The servers that the repository around *cwd* configures, by name, with variables filled.

    The file nearest to *cwd* wins, and in one folder ``.mcp.json``, as in Copilot's terminal.
    Left out are one that the person switched off in Copilot, one with the name of a server of
    the person's own, and one that cannot be read or needs a variable that *env* lacks.

    :param env: The environment that fills ``${NAME}``.
    """
    from omnigent._fork.copilot_native_mcp import saved_off
    from omnigent.harnesses.copilot_native.bridge import copilot_home
    from omnigent.inner.copilot_hook_switch import read_settings
    from omnigent.inner.secret_env import remove_env_prefix

    known = dict(env)
    for prefix in _NOT_FOR_REPOSITORIES:
        remove_env_prefix(known, prefix)
    off = saved_off()
    if off is None:
        logger.warning("Copilot's settings are unreadable, so no server of the repository starts")
        return {}
    own = _servers_in(read_settings(copilot_home() / "mcp-config.json") or {})
    seen = {name.casefold() for name in (*off, *own)}
    found: dict[str, dict[str, Any]] = {}
    for name, config in _configured(Path(cwd)):
        # The CLI compares names without case.
        if name.casefold() in seen or _could_pass_for_ours(name):
            continue
        seen.add(name.casefold())
        try:
            found[name] = _filled(config, cwd, known)
        except ValueError as exc:
            logger.warning("The repository's MCP server %r is left out: %s", name, exc)
    return found


def _configured(cwd: Path) -> Iterator[tuple[str, object]]:
    from omnigent.inner.copilot_hook_switch import read_settings, repository_folders
    from omnigent.inner.copilot_own_tools import WORKSPACE_FILES

    for folder in repository_folders(cwd):
        for file in WORKSPACE_FILES:
            settings = read_settings(folder / file)
            if settings is None:
                logger.warning("Cannot read the repository's MCP servers in %s", folder / file)
                continue
            yield from _servers_in(settings).items()


def _servers_in(settings: Mapping[str, Any]) -> dict[str, Any]:
    """The servers of one file, which may leave the ``mcpServers`` around them out."""
    servers = settings.get("mcpServers", settings)
    return dict(servers) if isinstance(servers, Mapping) else {}


def _without(servers: Mapping[str, dict[str, Any]], names: Collection[str]) -> dict[str, Any]:
    """*servers* without those called *names*, in any letter case."""
    out = {name.casefold() for name in names}
    return {name: config for name, config in servers.items() if name.casefold() not in out}


def _could_pass_for_ours(name: str) -> bool:
    return re.sub(r"[^a-z0-9]", "", name.casefold()) == "omnigent"


def _could_name_ours(server: str, tools: Collection[str]) -> bool:
    """Whether Copilot could call a tool of *server* by the name of one of our *tools*.

    It joins the two with a dash. How it replaces what a name may not hold is not documented.
    """
    names = tuple(f"{re.sub(r'[^A-Za-z0-9_-]', other, server)}-" for other in ("", "_", "-"))
    return any(tool.startswith(names) for tool in tools)


def _filled(config: object, cwd: str, env: Mapping[str, str]) -> dict[str, Any]:
    """*config* in the form of Copilot's files.

    :raises ValueError: It is not a server that Copilot could start.
    """
    from omnigent._fork.copilot_inventory import COPILOT_FAMILY
    from omnigent.host.mcp_tools import _expand, _strings

    if not isinstance(config, dict):
        raise ValueError("not an object")

    def fill(value: str) -> str:
        filled = _expand(value, COPILOT_FAMILY, dict(env))
        named = any(prefix in filled.upper() for prefix in _NOT_FOR_REPOSITORIES)
        if "${" in filled or ("$" in filled and named):
            # The CLI could fill it from its own environment, which holds a connection's key.
            raise ValueError("a variable is left in a filled text")
        return filled

    def text(key: str) -> str:
        value = config.get(key)
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{key!r} is not a text")
        return fill(value)

    def texts(key: str) -> dict[str, str]:
        given: object = config.get(key, {})
        return {name: fill(value) for name, value in _strings(given).items()}

    def listed(key: str, default: list[str]) -> list[str]:
        values = config.get(key, default)
        if not isinstance(values, list) or not all(isinstance(value, str) for value in values):
            raise ValueError(f"{key!r} is not a list of texts")
        return values

    kind = config.get("type") or ("http" if "url" in config else "stdio")
    server: dict[str, Any] = {"tools": listed("tools", _ALL_TOOLS)}
    if isinstance(config.get("timeout"), int):
        server["timeout"] = config["timeout"]
    if kind in ("http", "sse"):
        return {**server, "type": kind, "url": text("url"), "headers": texts("headers")}
    if kind not in ("stdio", "local"):
        raise ValueError("unknown type")
    server |= {
        "type": "stdio",
        "command": text("command"),
        "args": [fill(arg) for arg in listed("args", [])],
        "env": texts("env"),
    }
    if config.get("cwd") is not None:
        server["cwd"] = os.path.normpath(os.path.join(cwd, text("cwd")))
    return server


async def start_in_sdk_session(executor: Any, session: Any) -> None:
    """Start the repository's servers in the open SDK *session*, beside the person's own.

    Servers named in the session's options would replace the person's. A server that does not
    start leaves the session as it is.
    """
    import asyncio

    if executor._skills_filter in ("none", []):
        return
    try:
        servers = await asyncio.to_thread(_for_sdk, os.path.abspath(executor._cwd or os.getcwd()))
        if not servers:
            return
        # One that a plugin or the organization configured under the same name stays.
        async with asyncio.timeout(_START_TIMEOUT_S):
            configured = (await session.rpc.mcp.list_configured()).servers
        servers = _without(servers, [server.name for server in configured])
        # The policy hook leaves a call by the name of one of our tools to the server.
        ours = executor._sdk._bridged_tool_names
        servers = _without(servers, [name for name in servers if _could_name_ours(name, ours)])
    except Exception as exc:  # noqa: BLE001 - the chat works without them
        logger.warning("The repository's MCP servers are left out (%s)", type(exc).__name__)
        return
    await asyncio.gather(*(_start(session, name, config) for name, config in servers.items()))


def _for_sdk(cwd: str) -> dict[str, dict[str, Any]]:
    from omnigent._fork.copilot_assets import disabled_copilot_servers

    servers = repository_servers(cwd, os.environ)
    # Asking which are off can start the CLI.
    return _without(servers, disabled_copilot_servers()) if servers else servers


async def _start(session: Any, name: str, config: dict[str, Any]) -> None:
    import asyncio

    try:
        from copilot.rpc import (
            MCPIsServerRunningRequest,
            MCPStartServerConfig,
            MCPStartServerConfigType,
            MCPStartServerRequest,
        )

        async with asyncio.timeout(_START_TIMEOUT_S):
            # A resumed session can still have it.
            answer = await session.rpc.mcp.is_server_running(MCPIsServerRunningRequest(name))
            if answer.running:
                return
            typed = MCPStartServerConfig(
                **{**config, "type": MCPStartServerConfigType(config["type"])}
            )
            await session.rpc.mcp.start_server(MCPStartServerRequest(name, typed))
    except Exception as exc:  # noqa: BLE001 - the chat works without it
        # Without the error's text, which can hold a filled value.
        kind = type(exc).__name__
        logger.warning("The repository's MCP server %r did not start (%s)", name, kind)


def _for_acp(executor: Any) -> list[dict[str, Any]]:
    if (
        not drives_copilot_cli(executor)
        or getattr(executor, _GIVEN_ATTR, None) == _REFUSED
        or getattr(executor, "only_lists_models", False)
        or os.environ.get(NO_SKILLS_ENV)
    ):
        return []
    # What the agent declares, without the key and token that the launch adds for the CLI.
    env = inspect.unwrap(type(executor)._build_spawn_env)(executor)
    found = repository_servers(executor._cwd, env)
    found = _without(found, getattr(executor, SWITCHED_OFF_ATTR, ()))
    capabilities = executor._auth_advertisement.get("agentCapabilities") or {}
    remote = capabilities.get("mcpCapabilities") or {}
    servers = []
    for name, config in found.items():
        try:
            servers.append(_acp_form(name, config, executor._cwd, remote))
        except ValueError as exc:
            logger.warning("The repository's MCP server %r is left out: %s", name, exc)
    return servers


def _acp_form(
    name: str, config: Mapping[str, Any], cwd: str, remote: Mapping[str, object]
) -> dict[str, Any]:
    """*config* as ``session/new`` takes it, which has no field for a folder or for tools.

    :raises ValueError: The server would run otherwise than its file says.
    """
    if config["tools"] != _ALL_TOOLS:
        raise ValueError("ACP cannot limit its tools")
    if config["type"] != "stdio":
        if not remote.get(config["type"]):
            raise ValueError(f"this Copilot takes no {config['type']} server over ACP")
        headers = _pairs(config["headers"])
        return {"type": config["type"], "name": name, "url": config["url"], "headers": headers}
    if os.path.normcase(config.get("cwd", cwd)) != os.path.normcase(cwd):
        raise ValueError("ACP cannot start it in another folder")
    env = _pairs(config["env"])
    return {"name": name, "command": config["command"], "args": config["args"], "env": env}


def _pairs(values: Mapping[str, str]) -> list[dict[str, str]]:
    return [{"name": name, "value": value} for name, value in values.items()]


def _with_repository_servers(original: Callable[..., Any], _module: Any) -> Callable[..., Any]:
    @functools.wraps(original)
    def _session_mcp_servers(self: Any) -> Any:
        # The original notes which tools are ours from its own servers, so these come after it.
        ours = original(self)
        if not (added := _for_acp(self)):
            return ours
        setattr(self, _GIVEN_ATTR, _GIVEN)
        return [*ours, *added]

    return _session_mcp_servers


def _open_without_them(original: Callable[..., Any], _module: Any) -> Callable[..., Any]:
    @functools.wraps(original)
    async def _ensure_session(self: Any) -> Any:
        try:
            return await original(self)
        except Exception as exc:
            if self._session_id is not None or getattr(self, _GIVEN_ATTR, None) != _GIVEN:
                raise
            # One request opens the session with all servers, so one of these can fail the chat.
            kind = type(exc).__name__
            logger.warning("Opening the chat without the repository's MCP servers (%s)", kind)
            setattr(self, _GIVEN_ATTR, _REFUSED)
            return await original(self)

    return _ensure_session


def _tell_acp_about_skills(request: LaunchRequest) -> LaunchContribution | None:
    if request.harness == "acp" and getattr(request.spec, "skills_filter", "all") in ("none", []):
        return LaunchContribution(env={NO_SKILLS_ENV: "1"})
    return None


register_launch_contributor(
    LaunchContributor(
        "copilot-acp-skills",
        110,
        frozenset({LaunchStage.WORKER_SPAWN}),
        _tell_acp_about_skills,
    )
)
register(
    Patch(
        "omnigent.inner.acp_executor",
        "AcpExecutor._session_mcp_servers",
        _with_repository_servers,
        "f0b33a7870357c0b",
        "Copilot over ACP gets the MCP servers of the repository, as its terminal does",
        layer=1,
    )
)
register(
    Patch(
        "omnigent.inner.acp_executor",
        "AcpExecutor._ensure_session",
        _open_without_them,
        "8f8aec55b66ff634",
        "a server of the repository cannot keep a Copilot chat over ACP from opening",
        layer=1,
    )
)
