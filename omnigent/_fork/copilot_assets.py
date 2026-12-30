"""What Settings opens and switches for Copilot: skill contents, MCP servers and their tools.

The listings are :mod:`omnigent._fork.copilot_inventory`'s. Reading, probing and storing the
switch stay upstream's: the patches here only tell those functions about Copilot.

A server turned off reaches no new session: the terminal and ACP start the CLI with
``--disable-mcp-server``, and the SDK session names it in ``mcp.disabled_servers``.
"""

# ruff: noqa: ARG001

from __future__ import annotations

import contextvars
import dataclasses
import functools
import logging
import os
import time
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from omnigent._fork import copilot_servers_note
from omnigent._fork.copilot_inventory import (
    COPILOT_FAMILY,
    CopilotListingError,
    copilot_cli_executable,
    copilot_mcp_servers,
    user_plugins,
    user_skills,
    with_agent_servers,
)
from omnigent._fork.patches import Patch, register
from omnigent.harness_entries import harness_entry
from omnigent.inner.copilot_cli_agent import (
    SWITCHED_OFF_ATTR,
    disable_server_args,
    drives_copilot_cli,
)
from omnigent.runtime.launch_contributions import (
    LaunchContribution,
    LaunchContributor,
    LaunchRequest,
    LaunchStage,
    register_launch_contributor,
)

if TYPE_CHECKING:
    from omnigent.host.mcp_inventory import ConfiguredMcpServer
    from omnigent.spec.types import SkillSpec

_logger = logging.getLogger(__name__)

# A host that reads Copilot's skills and probes its MCP servers.
CAP_COPILOT_ASSETS = "copilot_assets"
# How long a probe reuses the CLI's listing.
_LISTING_CACHE_S = 30.0
# The listing and upstream's probe together; the server waits 15 s for the answer.
PROBE_WITH_LISTING_S = 13.0

# The skill that the running content request asks for, and the plugin skill's id.
_wanted_skill: contextvars.ContextVar[tuple[str, str | None]] = contextvars.ContextVar(
    "copilot_wanted_skill"
)
# Copilot's servers, for upstream's lookup while it switches or probes one of them.
_listed_servers: contextvars.ContextVar[list[ConfiguredMcpServer] | None] = contextvars.ContextVar(
    "copilot_listed_mcp_servers", default=None
)


def _is_copilot(harness: str | None) -> bool:
    entry = harness_entry(harness)
    return entry is not None and entry.program == "copilot"


def _inside(path: Path, folder: Path) -> bool:
    """Whether *path*, with its links followed, is still in *folder*."""
    return path.resolve().is_relative_to(folder.resolve())


def _skill_in(folder: Path, name: str) -> SkillSpec | None:
    """The skill *name* that Copilot reads from *folder*: a skill's own, or a commands one."""
    from omnigent.spec.parser import _parse_skill
    from omnigent.spec.skill_sources import _parse_command

    skill_md = folder / "SKILL.md"
    if skill_md.is_file():
        return _parse_skill(skill_md) if _inside(skill_md, folder) else None
    for command in sorted(folder.glob("*.md")):
        if _inside(command, folder):
            spec = _parse_command(command, (command.stem,), name_from_frontmatter=True)
            if spec is not None and spec.name == name:
                return spec
    return None


def copilot_skill(executable: str, name: str, source_id: str | None) -> SkillSpec | None:
    """The listed skill *name* with its content, or the plugin skill that has *source_id*.

    Only the listings give a folder: nothing from the request becomes part of a path.
    """
    from omnigent.host.plugins import MAX_PLUGIN_NAME, _plugin_skills, _text

    if source_id is not None:
        for _entry, plugin, marketplace, directory in user_plugins(executable):
            if directory is None:
                continue
            for asset_id, skill in _plugin_skills(f"{plugin}@{marketplace}", directory):
                folder = skill.skill_dir
                if asset_id == source_id and folder and _inside(folder / "SKILL.md", folder):
                    label = (
                        f"{_text(plugin, MAX_PLUGIN_NAME)}:{_text(skill.name, MAX_PLUGIN_NAME)}"
                    )
                    return dataclasses.replace(skill, name=label, display_name=None)
        return None
    for listed, entry in user_skills(executable):
        path = entry.get("path")
        if listed != name or not isinstance(path, str) or not path:
            continue
        # The CLI names the folder; some listings name the file in it.
        folder = Path(path).parent if Path(path).name == "SKILL.md" else Path(path)
        spec = _skill_in(folder, name)
        return dataclasses.replace(spec, name=name, display_name=None) if spec else None
    return None


def _content_skills(original: Callable[..., Any], module: Any) -> Any:
    @functools.wraps(original)
    def resolve_harness_skills(ctx: Any, harness: str | None) -> list[SkillSpec]:
        if not _is_copilot(harness):
            return original(ctx, harness)
        executable = copilot_cli_executable()
        skill = copilot_skill(executable, *_wanted_skill.get()) if executable else None
        return [skill] if skill else []

    return resolve_harness_skills


def _read_copilot_content(original: Callable[..., Any], module: Any) -> Any:
    @functools.wraps(original)
    def read_skill_content(harness: str, name: str, source_id: str | None = None) -> Any:
        if not _is_copilot(harness):
            return original(harness, name, source_id=source_id)
        token = _wanted_skill.set((name, source_id))
        try:
            # The resolver above picks the one skill; upstream shapes and cuts the answer.
            return original(harness, name)
        finally:
            _wanted_skill.reset(token)

    return read_skill_content


def _one_copilot_id(original: Callable[..., Any], module: Any) -> Any:
    """Every Copilot id reads the same listing, under the family's own id."""

    @functools.wraps(original)
    def canonicalize_harness(harness: str | None) -> str | None:
        return COPILOT_FAMILY if _is_copilot(harness) else original(harness)

    return canonicalize_harness


def _require_copilot_assets(detail: str) -> Callable[..., Any]:
    """Refuse a host without Copilot's contents as upstream refuses an old one."""

    def factory(original: Callable[..., Any], module: Any) -> Any:
        @functools.wraps(original)
        async def request(*, host_conn: Any, harness: str, **kwargs: Any) -> Any:
            if _is_copilot(harness) and CAP_COPILOT_ASSETS not in host_conn.hello.capabilities:
                raise module.HTTPException(status_code=501, detail=detail)
            return await original(host_conn=host_conn, harness=harness, **kwargs)

        return request

    return factory


def _servers() -> list[ConfiguredMcpServer]:
    executable = copilot_cli_executable()
    return [] if executable is None else copilot_mcp_servers(executable)


def _with_listed_servers(original: Callable[..., Any], module: Any) -> Any:
    """Add Copilot's servers for a switch or a probe of Copilot, and for nothing else."""

    @functools.wraps(original)
    def configured_mcp_servers() -> list[ConfiguredMcpServer]:
        return [*original(), *(_listed_servers.get() or ())]

    return configured_mcp_servers


def _switch_copilot_server(original: Callable[..., Any], module: Any) -> Any:
    @functools.wraps(original)
    def _handle_set_mcp_server_enabled(self: Any, frame: Any) -> Any:
        if frame.harness != COPILOT_FAMILY:
            return original(self, frame)
        try:
            token = _listed_servers.set(_servers())
        except CopilotListingError as exc:
            return module.HostSetMcpServerEnabledResultFrame(
                frame.request_id, "failed", error=str(exc), error_code="io"
            )
        try:
            # Copilot's names are unique across its sources; a source id is Claude's notion.
            return original(self, dataclasses.replace(frame, source_id=None))
        finally:
            _listed_servers.reset(token)

    return _handle_set_mcp_server_enabled


def _servers_for_probe(tools: Any, name: str) -> list[ConfiguredMcpServer]:
    """Copilot's servers, listed again when the last list is old or does not have *name*."""
    expires, servers = vars(tools).get("_copilot_servers", (0.0, []))
    if expires <= time.monotonic() or all(s.summary["name"] != name for s in servers):
        servers = with_agent_servers(_servers())
        tools._copilot_servers = (time.monotonic() + _LISTING_CACHE_S, servers)
    return servers


def _probe_copilot_servers(original: Callable[..., Any], module: Any) -> Any:
    @functools.wraps(original)
    async def probe(
        self: Any,
        harness: str,
        name: str,
        plugin: str | None = None,
        source_id: str | None = None,
    ) -> Any:
        import asyncio

        if harness != COPILOT_FAMILY:
            return await original(self, harness, name, plugin, source_id)
        try:
            async with asyncio.timeout(PROBE_WITH_LISTING_S):
                # The listing starts the CLI, so it runs off the event loop.
                servers = await asyncio.to_thread(_servers_for_probe, self, name)
                token = _listed_servers.set(servers)
                try:
                    return await original(self, harness, name, plugin)
                finally:
                    _listed_servers.reset(token)
        except TimeoutError:
            return module._result("timeout")

    return probe


def _in_the_servers_folder(original: Callable[..., Any], module: Any) -> Any:
    """Start a Copilot server in its ``cwd``, which can name a variable of the server's own."""

    @functools.wraps(original)
    def _effective_config(server: ConfiguredMcpServer) -> Any:
        config, folder, transport = original(server)
        cwd = server.config.get("cwd")
        if server.summary["harness"] == COPILOT_FAMILY and cwd is not None:
            if not isinstance(cwd, str):
                raise ValueError("invalid working directory")
            env = {**os.environ, **module._strings(server.config.get("env", {}))}
            folder = folder / Path(module._expand(cwd, COPILOT_FAMILY, env)).expanduser()
        return config, folder, transport

    return _effective_config


def _with_copilot_executors(original: dict[str, Any], module: Any) -> Any:
    original[COPILOT_FAMILY] = ("copilot-native", "copilot", "acp:copilot-cli")
    return original


def _with_copilot_feature(original: dict[str, Any], module: Any) -> Any:
    # Copilot's switch is on with the MCP switches as a whole; it has no flag of its own.
    original[COPILOT_FAMILY] = module.Feature.MCP_DISABLED_SERVERS
    return original


def _reserve_the_relay_name(original: Callable[..., Any], module: Any) -> Any:
    """The CLI compares names without case, so any spelling would turn Omnigent's own off."""

    @functools.wraps(original)
    def _validate(key: Any) -> None:
        original(key)
        if key.harness == COPILOT_FAMILY and key.server.casefold() == "omnigent":
            raise module.DisabledServerWriteError("reserved_name")

    return _validate


def _name_is_the_key(original: Callable[..., Any], module: Any) -> Any:
    """A Copilot server is known by its name alone, as a launch turns it off."""

    @functools.wraps(original)
    def __init__(self: Any, harness: Any, server: Any, plugin: Any = None, **more: Any) -> None:
        original(self, harness, server, None if harness == COPILOT_FAMILY else plugin, **more)

    return __init__


def disabled_copilot_servers(session_id: str | None = None) -> list[str]:
    """The servers turned off for Copilot, when this launch applies the switches.

    Without those the organization manages, which Settings shows as on and locked. Starts the
    CLI when a server is turned off, so call it off the event loop.

    :param session_id: The session that starts, where the caller is the runner itself.
    """
    from omnigent.runner.identity import runner_mcp_disabled_servers_active_harnesses

    if COPILOT_FAMILY not in (runner_mcp_disabled_servers_active_harnesses() or ()):
        return []
    disabled = copilot_servers_note.switched_off()
    if not disabled:
        return []
    try:
        servers = _servers()
    except CopilotListingError as exc:
        _logger.warning("Every MCP server turned off for Copilot stays off: %s", exc)
        copilot_servers_note.leave_mark(session_id)
        servers = []
    # The CLI compares names without case.
    managed = {s.summary["name"].casefold() for s in servers if s.summary.get("managed")}
    return sorted(name for name in disabled if name.casefold() not in managed)


def servers_left_out(
    form: str, folder: str | None = None, session_id: str | None = None
) -> list[str]:
    """The servers that a launch of *form* must not start.

    These are the ones turned off, and with ``mcp: {inherit: false}`` every other server that
    the person did not allow: their own, a plugin's, the organization's and, where Copilot
    trusts *folder*, the repository's. Can start the CLI, so call it off the event loop.

    :param session_id: The session that starts, where the caller is the runner itself.
    :raises McpStrictModeError: Copilot did not list its servers, so that one the person did
        not allow could start.
    """
    from omnigent._fork.copilot_repository_mcp import foreign_repository_names, inheritance_of
    from omnigent.mcp_disabled_servers import McpStrictModeError

    off = disabled_copilot_servers(session_id)
    rule = inheritance_of(form)
    if rule.inherit:
        return off
    try:
        if copilot_cli_executable() is None:
            raise CopilotListingError("No `copilot` program was found to list its MCP servers")
        listed = with_agent_servers(_servers())
    except CopilotListingError as exc:
        raise McpStrictModeError(
            form,
            Path("copilot"),
            "no list of its MCP servers",
            problem=f"{exc}, so an MCP server that is not allowed could still load",
        ) from exc
    foreign = {name for s in listed if not rule.allows(name := s.summary["name"])}
    repository = foreign_repository_names(form, folder) if folder else []
    return sorted({*off, *foreign, *repository})


def _switch_off_acp_servers(original: Callable[..., Any], module: Any) -> Any:
    @functools.wraps(original)
    async def _start_process(self: Any) -> None:
        import asyncio

        # A restarted process keeps its arguments, so they are added once.
        if drives_copilot_cli(self) and not vars(self).get("_mcp_switches_added"):
            disabled = await asyncio.to_thread(servers_left_out, "acp:copilot-cli", self._cwd)
            self._argv += disable_server_args(disabled)
            setattr(self, SWITCHED_OFF_ATTR, disabled)
            self._mcp_switches_added = True
        await original(self)

    return _start_process


def _switch_off_sdk_servers(original: Callable[..., Any], module: Any) -> Any:
    @functools.wraps(original)
    def _session_options(self: Any, *args: Any) -> dict[str, Any]:
        options = original(self, *args)
        # The runtime neither starts nor signs in to a server named here.
        disabled = servers_left_out("copilot", self._executor._cwd)
        return {**options, "mcp": {"disabled_servers": disabled}} if disabled else options

    return _session_options


def _terminal_contribution(request: LaunchRequest) -> LaunchContribution | None:
    # Only a terminal starts in this stage.
    if not _is_copilot(request.harness):
        return None
    # The start adds the repository's, once it knows the folder (copilot_native_policy).
    disabled = servers_left_out("copilot-native", session_id=request.session_id)
    return LaunchContribution(args=tuple(disable_server_args(disabled)))


register_launch_contributor(
    LaunchContributor(
        "copilot-mcp-switches",
        62,
        frozenset({LaunchStage.NATIVE_SESSION}),
        _terminal_contribution,
    )
)


def _advertise_copilot_assets(capabilities: list[str], module: object) -> list[str]:
    if CAP_COPILOT_ASSETS not in capabilities:
        capabilities.append(CAP_COPILOT_ASSETS)
    return capabilities


for _patch in (
    Patch(
        "omnigent.host.frames",
        "HOST_CAPABILITIES",
        _advertise_copilot_assets,
        None,
        "advertise that this host reads Copilot's skills and probes its MCP servers",
        layer=3,
    ),
    Patch(
        "omnigent.host.skill_content",
        "resolve_harness_skills",
        _content_skills,
        "8d5c7fce5e6ee96e",
        "give the content of the one Copilot skill that a request names",
    ),
    Patch(
        "omnigent.host.skill_content",
        "read_skill_content",
        _read_copilot_content,
        "505251ae2e040295",
        "tell the resolver which Copilot skill, or plugin skill, a request names",
    ),
    Patch(
        "omnigent.server.routes.skills",
        "canonicalize_harness",
        _one_copilot_id,
        "bbe3e3fff437b4e0",
        "list every Copilot harness's skills under one id; an agent over ACP was only 'acp'",
    ),
    Patch(
        "omnigent.server.routes.skill_content",
        "canonicalize_harness",
        _one_copilot_id,
        "bbe3e3fff437b4e0",
        "read every Copilot harness's skills under one id",
    ),
    Patch(
        "omnigent.server.routes.skill_content",
        "request_host_skill_content",
        _require_copilot_assets("update the host to see skill contents"),
        "114fc1fd9f11a173",
        "refuse a host that cannot read Copilot's skills",
    ),
    Patch(
        "omnigent.server.routes.mcp_tools",
        "request_host_mcp_tools",
        _require_copilot_assets("update the host to list MCP tools"),
        "f623aa4687886207",
        "refuse a host that cannot probe Copilot's MCP servers",
    ),
    Patch(
        "omnigent.host.mcp_inventory",
        "configured_mcp_servers",
        _with_listed_servers,
        "99b18ca01d8e996d",
        "find a Copilot server that is switched or probed in the CLI's listing",
    ),
    Patch(
        "omnigent.host.connect",
        "HostProcess._handle_set_mcp_server_enabled",
        _switch_copilot_server,
        "3dc4887595d7d1e6",
        "switch a Copilot server, unless the organization manages it",
    ),
    Patch(
        "omnigent.host.mcp_tools",
        "HostMcpTools.probe",
        _probe_copilot_servers,
        "70a41543c18afd85",
        "list a Copilot server's tools without blocking the host's event loop",
    ),
    Patch(
        "omnigent.host.mcp_tools",
        "_effective_config",
        _in_the_servers_folder,
        "521d5268d303b75c",
        "probe a Copilot server in the folder it is configured to run in",
    ),
    Patch(
        "omnigent.mcp_disabled_servers",
        "HARNESS_EXECUTORS",
        _with_copilot_executors,
        None,
        "keep MCP switches for Copilot",
    ),
    Patch(
        "omnigent.mcp_disabled_servers",
        "_validate",
        _reserve_the_relay_name,
        "92e131170d98714a",
        "keep Omnigent's own server on in Copilot, however its name is written",
    ),
    Patch(
        "omnigent.mcp_disabled_servers",
        "ServerKey.__init__",
        _name_is_the_key,
        None,
        "keep one switch for each name of a Copilot server, with a plugin or without",
    ),
    Patch(
        "omnigent.server.feature_flags",
        "MCP_DISABLED_SERVERS_HARNESS_FEATURES",
        _with_copilot_feature,
        None,
        "release Copilot's MCP switch with the MCP switches",
    ),
    Patch(
        "omnigent.inner.acp_executor",
        "AcpExecutor._start_process",
        _switch_off_acp_servers,
        "1ebaae178a4ac72f",
        "start the Copilot CLI over ACP without the MCP servers turned off",
        layer=1,
    ),
    Patch(
        "omnigent.inner.copilot_sdk_session",
        "CopilotSdk._session_options",
        _switch_off_sdk_servers,
        "d1e17afa15c6b146",
        "start a Copilot SDK session without the MCP servers turned off",
    ),
):
    register(_patch)
