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
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from omnigent._fork.copilot_inventory import (
    COPILOT_FAMILY,
    copilot_cli_executable,
    copilot_mcp_servers,
    user_plugins,
    user_skills,
)
from omnigent._fork.patches import Patch, register
from omnigent.harness_entries import harness_entry
from omnigent.inner.copilot_cli_agent import drives_copilot_cli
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

# A host that reads Copilot's skills and probes its MCP servers.
CAP_COPILOT_ASSETS = "copilot_assets"
_DISABLE_FLAG = "--disable-mcp-server"

# The skill that the running content request asks for, and the plugin skill's id.
_wanted_skill: contextvars.ContextVar[tuple[str, str | None]] = contextvars.ContextVar(
    "copilot_wanted_skill"
)
# The listing a probe made off the event loop, for upstream's lookup on it.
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


def _find_copilot_server(original: Callable[..., Any], module: Any) -> Any:
    """Resolve a Copilot server, for the switch and the probe, from the CLI's listing."""

    @functools.wraps(original)
    def find_configured_server(
        harness: str,
        name: str,
        plugin: str | None = None,
        source_id: str | None = None,
        *,
        servers: list[ConfiguredMcpServer] | None = None,
    ) -> ConfiguredMcpServer:
        if harness != COPILOT_FAMILY:
            return original(harness, name, plugin, source_id, servers=servers)
        listed = _listed_servers.get()
        # Copilot's names are unique across its sources; a source id is Claude's notion.
        return original(harness, name, plugin, servers=_servers() if listed is None else listed)

    return find_configured_server


def _servers() -> list[ConfiguredMcpServer]:
    executable = copilot_cli_executable()
    return [] if executable is None else copilot_mcp_servers(executable)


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
        # The listing starts the CLI, so it runs off the loop that upstream's lookup is on.
        token = _listed_servers.set(await asyncio.to_thread(_servers))
        try:
            return await original(self, harness, name, plugin, source_id)
        finally:
            _listed_servers.reset(token)

    return probe


def _with_copilot_executors(original: dict[str, Any], module: Any) -> Any:
    original[COPILOT_FAMILY] = ("copilot-native", "copilot", "acp:copilot-cli")
    return original


def _with_copilot_feature(original: dict[str, Any], module: Any) -> Any:
    # Copilot's switch is on with the MCP switches as a whole; it has no flag of its own.
    original[COPILOT_FAMILY] = module.Feature.MCP_DISABLED_SERVERS
    return original


def _allow_plugin_keys(original: Callable[..., Any], module: Any) -> Any:
    """A Copilot plugin's server has a switch of its own, as Claude's has."""

    @functools.wraps(original)
    def _validate(key: Any) -> None:
        if key.harness == COPILOT_FAMILY:
            key = dataclasses.replace(key, plugin=None)
        original(key)

    return _validate


def disabled_copilot_servers() -> list[str]:
    """The servers turned off for Copilot, when this launch applies the switches."""
    from omnigent.mcp_disabled_servers import read_disabled_servers
    from omnigent.runner.identity import runner_mcp_disabled_servers_active_harnesses

    if COPILOT_FAMILY not in (runner_mcp_disabled_servers_active_harnesses() or ()):
        return []
    return sorted({key.server for key in read_disabled_servers() if key.harness == COPILOT_FAMILY})


def disable_server_args() -> list[str]:
    return [arg for name in disabled_copilot_servers() for arg in (_DISABLE_FLAG, name)]


def _switch_off_acp_servers(original: Callable[..., Any], module: Any) -> Any:
    @functools.wraps(original)
    async def _start_process(self: Any) -> None:
        import asyncio

        # A restarted process keeps its arguments, so they are added once.
        if drives_copilot_cli(self) and not vars(self).get("_mcp_switches_added"):
            self._argv += await asyncio.to_thread(disable_server_args)
            self._mcp_switches_added = True
        await original(self)

    return _start_process


def _switch_off_sdk_servers(original: Callable[..., Any], module: Any) -> Any:
    @functools.wraps(original)
    def _session_options(self: Any, *args: Any) -> dict[str, Any]:
        options = original(self, *args)
        # The runtime neither starts nor signs in to a server named here.
        disabled = disabled_copilot_servers()
        return {**options, "mcp": {"disabled_servers": disabled}} if disabled else options

    return _session_options


def _terminal_contribution(request: LaunchRequest) -> LaunchContribution | None:
    # Only a terminal starts in this stage.
    if not _is_copilot(request.harness):
        return None
    return LaunchContribution(args=tuple(disable_server_args()))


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
        "find_configured_server",
        _find_copilot_server,
        "44709705012c69d8",
        "resolve a Copilot server from the CLI's listing",
    ),
    Patch(
        "omnigent.host.mcp_tools",
        "HostMcpTools.probe",
        _probe_copilot_servers,
        "70a41543c18afd85",
        "list a Copilot server's tools without blocking the host's event loop",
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
        _allow_plugin_keys,
        "92e131170d98714a",
        "keep the switch of a server that a Copilot plugin brings",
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
        "e9140a75805f2641",
        "start a Copilot SDK session without the MCP servers turned off",
    ),
):
    register(_patch)
