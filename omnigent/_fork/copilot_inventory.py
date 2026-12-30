"""Copilot CLI's user-level MCP servers, skills and plugins for the host inventory.

The Copilot SDK and the Copilot CLI (``acp:copilot-cli``) keep configuration in
``$COPILOT_HOME`` (default ``~/.copilot``). The family asks the CLI for it with
``mcp``, ``skill`` and ``plugin`` ``list --json`` and reports it in the shapes the
other families use. Builtin, project and workspace entries are left out: the CLI
ships them, or they belong to one checkout rather than to the user.

A missing or failing CLI never fails the whole inventory: the MCP and skill lists
are empty with a plain reason, and the plugin list is upstream's error state.
"""

# ruff: noqa: ARG001

from __future__ import annotations

import contextlib
import dataclasses
import functools
import json
import logging
import os
import re
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextvars import ContextVar
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypeVar

from omnigent._fork.patches import Patch, register
from omnigent.harness_entries import harness_entry
from omnigent.inner.copilot_cli_agent import COPILOT_PRIVACY_ENV

if TYPE_CHECKING:
    from omnigent.host.frames import HostFrame
    from omnigent.host.mcp_inventory import (
        ConfiguredMcpServer,
        HostMcpInventory,
        McpServerSummary,
    )
    from omnigent.spec.skill_sources import SkillSourceContext
    from omnigent.spec.types import SkillSpec

_logger = logging.getLogger(__name__)

_T = TypeVar("_T")

COPILOT_FAMILY = "copilot"
# A host that lists Copilot's plugins; one without it would answer with Claude's.
CAP_COPILOT_PLUGINS = "copilot_plugins"
# The manifest locations Copilot accepts, in its lookup order.
_PLUGIN_MANIFESTS = (
    ".plugin/plugin.json",
    "plugin.json",
    ".github/plugin/plugin.json",
    ".claude-plugin/plugin.json",
)
# A root ``plugin.json`` of the Agent Plugins format wins over them and keeps parts elsewhere:
# (MCP files, hook paths, commands folder) by format.
_AGENT_PLUGINS_SCHEMA = "https://agent-plugins.org/schemas/"
_PLUGIN_LAYOUT = ((".mcp.json", ".github/mcp.json"), ("hooks", "hooks.json"), "commands")
_AGENT_PLUGIN_LAYOUT = (
    ("mcp.json",),
    ("com.github.copilot/hooks",),
    "com.github.copilot/commands",
)
# Each listing starts the CLI (about 1 s here).
COPILOT_LISTING_TIMEOUT_S = 10.0
# Copilot's own sources: shipped with the CLI, or tied to one workspace.
_NOT_USER_SOURCES = frozenset({"builtin", "project", "workspace"})
_COPILOT_EXECUTABLE_NAME = "copilot"
_NOT_AVAILABLE = "GitHub Copilot skills not available: it is not installed on this host."
# The host's plugin answer when it has no ``copilot`` program to list them with.
_PLUGINS_CLI_MISSING = "copilot is not installed"


class CopilotListingError(Exception):
    """A Copilot listing that could not be read; the message is a plain reason."""


def copilot_cli_executable() -> str | None:
    """The executable that lists Copilot's inventory on this host, or ``None``.

    The ``acp:copilot-cli`` runtime wins when it is the ``copilot`` executable. An
    SDK-only host uses the runtime that ``COPILOT_CLI_PATH`` names; the SDK's own
    on-demand download is not resolved, so that host counts as having none.
    """
    from omnigent._fork.harness_startup_copilot import (
        COPILOT_ACP_HARNESS,
        COPILOT_SDK_HARNESS,
        describe_copilot_startup,
    )

    acp = describe_copilot_startup(COPILOT_ACP_HARNESS)
    if acp.resolved_path is not None and (
        Path(acp.resolved_path).stem.lower() == _COPILOT_EXECUTABLE_NAME
    ):
        return acp.resolved_path
    sdk = describe_copilot_startup(COPILOT_SDK_HARNESS)
    if sdk.command_source == "env" and sdk.resolved_path is not None:
        return sdk.resolved_path
    return None


def copilot_listing_env() -> dict[str, str]:
    """The host environment for a read-only listing, with the host's Copilot home as default."""
    from omnigent.harnesses.copilot_native.bridge import copilot_home

    # Inventory reads must not trigger self-updates or telemetry, regardless of the flag.
    env = {**os.environ, **COPILOT_PRIVACY_ENV, "COPILOT_AUTO_UPDATE": "false"}
    # The listing runs in another folder, where a relative home would name another place.
    env["COPILOT_HOME"] = str(copilot_home().absolute())
    return env


def _run_listing(executable: str, *args: str, env: Mapping[str, str] | None = None) -> object:
    """Run ``copilot <args> --json`` and parse its stdout.

    :param env: The command's environment; the host's own by default.
    :raises CopilotListingError: The command missed its deadline or could not start,
        failed, or printed no JSON.
    """
    from omnigent.inner import _proc

    command = f"`copilot {' '.join(args)}`"
    # The CLI labels skills by where they sit relative to its working directory, so an
    # empty directory keeps every checkout's own entries out of the host's listing.
    # ``run_isolated`` stops the whole tree, so a ``copilot.cmd`` shim cannot outlive it.
    try:
        with tempfile.TemporaryDirectory(prefix="copilot-inventory-") as empty_dir:
            result = _proc.run_isolated(
                [executable, *args, "--json"],
                timeout=COPILOT_LISTING_TIMEOUT_S,
                capture_output=True,
                stdin=subprocess.DEVNULL,
                encoding="utf-8",
                errors="replace",
                cwd=empty_dir,
                env=dict(env) if env is not None else copilot_listing_env(),
            )
    except (OSError, subprocess.TimeoutExpired):
        raise CopilotListingError(
            f"{command} did not finish within {COPILOT_LISTING_TIMEOUT_S:g}s or could not run"
        ) from None
    if result.returncode != 0:
        raise CopilotListingError(f"{command} exited {result.returncode}")
    try:
        return json.loads(result.stdout)
    except ValueError:
        raise CopilotListingError(f"{command} returned unreadable output") from None


def _is_user_level(entry: Mapping[str, object]) -> bool:
    return entry.get("source") not in _NOT_USER_SOURCES


def copilot_mcp_servers(executable: str) -> list[ConfiguredMcpServer]:
    """User-level MCP servers from ``copilot mcp list --json``, reduced to inventory summaries.

    Entries keep ``env``, headers, arguments and URLs on the host only; the summary
    carries the name, transport and the URL's host, as the other families do.
    """
    from omnigent.host.mcp_inventory import (
        OMNIGENT_RELAY_SERVER,
        ConfiguredMcpServer,
        _summary,
    )

    data = _run_listing(executable, "mcp", "list")
    servers = data.get("mcpServers") if isinstance(data, dict) else None
    if not isinstance(servers, dict):
        raise CopilotListingError("`copilot mcp list` returned unreadable output")
    out: list[ConfiguredMcpServer] = []
    for name, config in servers.items():
        if not isinstance(config, Mapping) or not _is_user_level(config):
            continue
        if name.casefold() == OMNIGENT_RELAY_SERVER:
            # The CLI turns a server off by its name in any case: this would be Omnigent's own.
            continue
        config = _with_known_transport(config)
        plugin = config.get("sourcePlugin")
        summary = _summary(
            name,
            config,
            COPILOT_FAMILY,
            plugin if isinstance(plugin, str) and plugin else None,
            managed=config.get("source") == "managed",
        )
        # A plugin's server names its folder through the variables that Copilot sets for it.
        env = config.get("env")
        root = env.get("CLAUDE_PLUGIN_ROOT") if isinstance(env, Mapping) else None
        if summary is not None:
            out.append(
                ConfiguredMcpServer(summary, config, Path(root) if isinstance(root, str) else None)
            )
    return out


def _with_known_transport(config: Mapping[str, Any]) -> Mapping[str, Any]:
    """*config* with upstream's word ``stdio`` for the transport that Copilot also calls local."""
    return {**config, "type": "stdio"} if config.get("type") == "local" else config


def with_agent_servers(listed: list[ConfiguredMcpServer]) -> list[ConfiguredMcpServer]:
    """*listed* and the servers that only the person's own agent files bring.

    ``copilot mcp list`` leaves these out: Copilot starts them with the agent. A name that is
    listed already stays the one row it has, because the name is the key of a row.
    """
    from omnigent.host.mcp_inventory import (
        OMNIGENT_RELAY_SERVER,
        ConfiguredMcpServer,
        _summary,
    )
    from omnigent.inner.copilot_hook_switch import agent_file_servers, person_agent_folder

    taken = {OMNIGENT_RELAY_SERVER, *(server.summary["name"].casefold() for server in listed)}
    found: dict[str, ConfiguredMcpServer] = {}
    for path in sorted(person_agent_folder().rglob("*.md", case_sensitive=False)):
        agent = re.sub(r"(\.agent)?\.md$", "", path.name, flags=re.IGNORECASE)
        for name, config in agent_file_servers(path).items():
            key = str(name).casefold()
            if key in taken or not isinstance(config, Mapping):
                continue
            if key in found:
                found[key].summary["agent"] += f", {agent}"
                continue
            config = _with_known_transport(config)
            summary = _summary(name, config, COPILOT_FAMILY)
            if summary is not None:
                summary["agent"] = agent
                found[key] = ConfiguredMcpServer(summary, config)
    return [*listed, *found.values()]


def session_mcp_servers(
    executable: str, folder: Path, env: Mapping[str, str] | None = None
) -> list[str]:
    """The name of every MCP server that a session in *folder* gets from its configuration.

    Copilot leaves out the servers of a folder that it does not trust.

    :param env: What the session's CLI starts with; the host's own environment by default.
    """
    env = {**(env or copilot_listing_env()), **COPILOT_PRIVACY_ENV, "COPILOT_AUTO_UPDATE": "false"}
    data = _run_listing(executable, "-C", str(folder), "mcp", "list", env=env)
    servers = data.get("mcpServers") if isinstance(data, dict) else None
    if not isinstance(servers, dict):
        raise CopilotListingError("`copilot mcp list` returned unreadable output")
    return list(servers)


def copilot_skill_specs(executable: str, skills_filter: str | list[str]) -> list[SkillSpec]:
    """Enabled user-level skills from ``copilot skill list --json``, filtered as the spec asks."""
    from omnigent.host.plugins import MAX_PLUGIN_DESCRIPTION, _text
    from omnigent.spec.types import SkillSpec

    if skills_filter == "none" or skills_filter == []:
        return []
    wanted = set(skills_filter) if isinstance(skills_filter, list) else None
    out: list[SkillSpec] = []
    for name, entry in user_skills(executable):
        if wanted is not None and name not in wanted:
            continue
        description = _text(entry.get("description"), MAX_PLUGIN_DESCRIPTION) or ""
        out.append(SkillSpec(name=name, description=description, content=""))
    return out


def user_skills(executable: str) -> Iterator[tuple[str, dict[str, Any]]]:
    """The enabled user-level skills of ``copilot skill list --json``, by the name shown."""
    from omnigent.host.plugins import MAX_PLUGIN_NAME, _text

    data = _run_listing(executable, "skill", "list")
    if not isinstance(data, list):
        raise CopilotListingError("`copilot skill list` returned unreadable output")
    for entry in data:
        if not isinstance(entry, dict) or entry.get("enabled") is not True:
            continue
        if not _is_user_level(entry):
            continue
        name = _text(entry.get("name"), MAX_PLUGIN_NAME)
        if name:
            yield name, entry


def _is_agent_plugin(manifest: Mapping[str, object]) -> bool:
    return str(manifest.get("$schema")).startswith(_AGENT_PLUGINS_SCHEMA)


def _plugin_manifest(directory: Path) -> dict[str, Any]:
    """The manifest Copilot reads for the plugin in *directory*; empty when there is none."""
    from omnigent.spec.skill_sources import _read_json

    root = _read_json(directory / "plugin.json")
    if root is not None and _is_agent_plugin(root):
        return root
    found = (_read_json(directory / relative) for relative in _PLUGIN_MANIFESTS)
    return next((manifest for manifest in found if manifest is not None), {})


def _plugin_directory(entry: Mapping[str, object], name: str, marketplace: str) -> Path | None:
    """The folder Copilot loads one listed plugin from, or ``None`` when it is not there.

    A plugin of a local-directory marketplace stays in its source folder, which the
    listing names. Copilot copies every other one under ``installed-plugins``: by
    marketplace, or, for one installed from a path or repository, into a folder of
    ``_direct`` whose name only the manifest inside identifies.
    """
    from omnigent.harnesses.copilot_native.bridge import copilot_home

    installed = copilot_home() / "installed-plugins"
    root = entry.get("rootPath")
    candidates: Iterable[Path]
    if isinstance(root, str) and root:
        candidates = [Path(root)]
    elif marketplace:
        candidates = [installed / marketplace / name]
    else:
        candidates = (
            folder
            for folder in sorted((installed / "_direct").glob("*"))
            if _plugin_manifest(folder).get("name") == name
        )
    return next((folder for folder in candidates if folder.is_dir()), None)


def user_plugins(executable: str) -> Iterator[tuple[dict[str, Any], str, str, Path | None]]:
    """The user's plugins as ``copilot plugin list --json`` names them, each with its folder.

    A plugin whose folder is not found stays in the list, with ``None`` for it.
    """
    data = _run_listing(executable, "plugin", "list")
    if not isinstance(data, list):
        raise CopilotListingError("`copilot plugin list` returned unreadable output")
    for entry in data:
        if not isinstance(entry, dict) or not _is_user_level(entry):
            continue
        name, marketplace = entry.get("name"), entry.get("marketplace")
        if not isinstance(name, str) or not name:
            continue
        marketplace = marketplace if isinstance(marketplace, str) else ""
        yield entry, name, marketplace, _plugin_directory(entry, name, marketplace)


def copilot_plugin_rows(executable: str) -> list[dict[str, object]]:
    """The user's Copilot plugins, with the fields and limits of upstream's plugin list."""
    from omnigent.host.mcp_inventory import _servers_in, _summary
    from omnigent.host.plugins import (
        MAX_PLUGIN_DESCRIPTION,
        MAX_PLUGIN_ITEMS,
        MAX_PLUGIN_NAME,
        MAX_PLUGINS,
        _plugin_skills,
        _text,
    )
    from omnigent.spec.skill_sources import _plugin_asset_id, _read_json

    rows: list[dict[str, object]] = []
    for entry, name, marketplace, directory in user_plugins(executable):
        key = f"{name}@{marketplace}"
        manifest = _plugin_manifest(directory) if directory else {}
        mcp_files, hook_paths, commands = (
            _AGENT_PLUGIN_LAYOUT if _is_agent_plugin(manifest) else _PLUGIN_LAYOUT
        )
        servers = dict(_servers_in(manifest))
        if directory:
            for relative in mcp_files:
                servers.update(_servers_in(_read_json(directory / relative)))
        server_names = [
            server
            for server, config in servers.items()
            if _summary(server, config, COPILOT_FAMILY) is not None
        ][:MAX_PLUGIN_ITEMS]
        skills = _plugin_skills(key, directory) if directory else []
        rows.append(
            {
                "id": _plugin_asset_id(key, "plugin"),
                "harness": COPILOT_FAMILY,
                "name": _text(name, MAX_PLUGIN_NAME),
                "marketplace": _text(marketplace, MAX_PLUGIN_NAME),
                "version": _text(entry.get("version"), MAX_PLUGIN_NAME),
                "description": _text(manifest.get("description"), MAX_PLUGIN_DESCRIPTION),
                "enabled": entry.get("enabled") is True,
                "skills": [_text(skill.name, MAX_PLUGIN_NAME) for _, skill in skills],
                "skill_entries": [
                    {"id": source_id, "name": _text(skill.name, MAX_PLUGIN_NAME)}
                    for source_id, skill in skills
                ],
                "mcp_servers": [_text(server, MAX_PLUGIN_NAME) for server in server_names],
                "mcp_entries": [
                    {
                        "id": _plugin_asset_id(key, "mcp", server),
                        "name": _text(server, MAX_PLUGIN_NAME),
                    }
                    for server in server_names
                ],
                "has_hooks": any((directory / path).exists() for path in hook_paths if directory)
                or bool(manifest.get("hooks")),
                "has_commands": bool(directory and (directory / commands).is_dir())
                or bool(manifest.get("commands")),
            }
        )
        if len(rows) >= MAX_PLUGINS:
            break
    return rows


def _listing_or_empty(what: str, read: Callable[[str], list[_T]]) -> list[_T]:
    """Read one family listing; an absent or failing CLI gives an empty list and a log line."""
    try:
        executable = copilot_cli_executable()
        if executable is None:
            return []
        return read(executable)
    except CopilotListingError as exc:
        _logger.warning("Copilot %s not listed: %s", what, exc)
    except Exception:
        _logger.exception("Copilot %s listing failed", what)
    return []


def _copilot_skills_for(ctx: SkillSourceContext) -> list[SkillSpec]:
    """Skills for the Settings catalog; a missing or failing CLI is reported as a warning."""

    def incomplete(reason: str) -> list[SkillSpec]:
        if ctx.warnings is not None:
            ctx.warnings.append(reason)
        return []

    try:
        executable = copilot_cli_executable()
        if executable is None:
            return incomplete(_NOT_AVAILABLE)
        return copilot_skill_specs(executable, ctx.skills_filter)
    except CopilotListingError as exc:
        _logger.warning("Copilot skills not listed: %s", exc)
        return incomplete(f"GitHub Copilot skills unavailable: {exc}.")
    except Exception:
        _logger.exception("Copilot skills listing failed")
        return incomplete("GitHub Copilot skills unavailable; see the host log for details.")


class _CopilotMcpCache:
    """One inventory's Copilot rows, rescanned after the base inventory's TTL."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.cached: tuple[float, list[McpServerSummary]] | None = None


def _with_copilot_mcp(
    original: Callable[[HostMcpInventory], list[McpServerSummary]], module: Any
) -> Any:
    """Add Copilot summaries to the inventory list only, not the probes, toggles or Pi sync."""

    @functools.wraps(original)
    def discover(self: HostMcpInventory, *families: str) -> list[McpServerSummary]:
        servers = original(self)
        if COPILOT_FAMILY not in families:
            return servers
        cache = vars(self).setdefault("_copilot_cache", _CopilotMcpCache())
        with cache.lock:
            if cache.cached is None or cache.cached[0] <= time.monotonic():
                rows = [
                    s.summary
                    for s in _listing_or_empty(
                        "MCP servers",
                        lambda executable: with_agent_servers(copilot_mcp_servers(executable)),
                    )
                ]
                cache.cached = (time.monotonic() + module.MCP_INVENTORY_CACHE_TTL_SECONDS, rows)
            copilot = [dict(row) for row in cache.cached[1]]
        overlay = module._auth_status_overlay()
        # No switch for an agent's server: Copilot does not say that switching off reaches it.
        of_agents = [row for row in copilot if "agent" in row]
        own = [row for row in copilot if "agent" not in row]
        rows = module.apply_enabled_status(module.apply_auth_status(own, overlay))
        return [*servers, *rows, *of_agents]

    return discover


def _is_home_scope(ctx: SkillSourceContext) -> bool:
    """Whether the request lists the user's home, as Settings does, not a workspace or folder."""
    return all(root == ctx.home for root in ctx.roots)


def _with_copilot_skills(
    original: Callable[[SkillSourceContext, str | None], list[SkillSpec]], module: object
) -> object:
    @functools.wraps(original)
    def resolve_harness_skills(ctx: SkillSourceContext, harness: str | None) -> list[SkillSpec]:
        # A workspace request keeps upstream's list, which the New Chat menu shows.
        headless = harness_entry(harness) in (("copilot", "headless"), ("copilot", "acp"))
        if not headless or not _is_home_scope(ctx):
            return original(ctx, harness)
        return _copilot_skills_for(ctx)

    return resolve_harness_skills


def _copilot_folder_skills(ctx: SkillSourceContext, *, typed_only: bool) -> list[SkillSpec]:
    """The skills of the folders that a Copilot session loads, named as Copilot does.

    :param typed_only: Without those that are for the model alone, as the slash menu is.
    """
    from omnigent.inner.copilot_hook_switch import skill_folders, switched_off_skills
    from omnigent.spec.parser import _discover_skills, skill_matches_names

    if ctx.skills_filter in ("none", []) or not ctx.roots:
        return []
    wanted = ctx.skills_filter if isinstance(ctx.skills_filter, list) else None
    # The first root is the folder of the session. All forms read the same folders: the CLI by
    # itself, and the SDK gets them as its option.
    named: dict[str, SkillSpec] = {}
    for folder in skill_folders(ctx.roots[0]):
        for skill in _discover_skills(folder, skipped=[]):
            if typed_only and not skill.user_invocable:
                continue
            if wanted is None or skill_matches_names(skill, wanted):
                # Copilot takes the name in the file, not the one of its folder.
                name = skill.display_name or skill.name
                named.setdefault(name, dataclasses.replace(skill, name=name, display_name=None))
    off = switched_off_skills()
    return [skill for name, skill in named.items() if name not in off]


def _with_copilot_session_skills(
    original: Callable[[SkillSourceContext, str | None], list[SkillSpec]], module: object
) -> object:
    """List the skills of a Copilot session's folders in place of the generic walk."""

    @functools.wraps(original)
    def resolve_harness_skills(ctx: SkillSourceContext, harness: str | None) -> list[SkillSpec]:
        entry = harness_entry(harness)
        if entry is None or entry[0] != "copilot":
            return original(ctx, harness)
        return _copilot_folder_skills(ctx, typed_only=True)

    return resolve_harness_skills


# The harness of the session whose skill tools are built: the agent file can name another one.
_SKILL_HARNESS: ContextVar[str | None] = ContextVar("copilot_skill_harness", default=None)


def _in_the_sessions_harness(original: Callable[..., Any], module: Any) -> Any:
    @functools.wraps(original)
    async def execute_tool(**kwargs: Any) -> str:
        if kwargs.get("tool_name") not in ("load_skill", "read_skill_file"):
            return await original(**kwargs)
        token = _SKILL_HARNESS.set(kwargs.get("effective_harness"))
        try:
            return await original(**kwargs)
        finally:
            _SKILL_HARNESS.reset(token)

    return execute_tool


def _of_the_declared_harness(original: Callable[[Any], None], module: object) -> Any:
    @functools.wraps(original)
    def register_skill_tools(self: Any) -> None:
        executor = self._spec.executor
        declared = executor.config.get("harness") or executor.type
        token = _SKILL_HARNESS.set(_SKILL_HARNESS.get() or declared)
        try:
            original(self)
        finally:
            _SKILL_HARNESS.reset(token)

    return register_skill_tools


def _with_the_clis_skills(original: Callable[..., None], module: object) -> Any:
    """Give ``load_skill`` of a Copilot session the skills that Copilot loads, not Claude's."""

    @functools.wraps(original)
    def initialize(
        self: Any,
        skills: list[SkillSpec],
        agent_root: Path | None = None,
        skills_filter: str | list[str] = "all",
        **kwargs: Any,
    ) -> None:
        harness = _SKILL_HARNESS.get()
        entry = harness_entry(harness)
        if entry is not None and entry[0] == "copilot":
            from omnigent.spec.skill_sources import skill_source_context_from_env

            # As upstream: a runner can outlive its working directory.
            with contextlib.suppress(OSError):
                ctx = skill_source_context_from_env(
                    roots=(agent_root or Path.cwd(),),
                    harness=harness,
                    skills_filter=skills_filter,
                )
                bundled = {skill.name for skill in skills}
                found = _copilot_folder_skills(ctx, typed_only=False)
                skills = [*skills, *(skill for skill in found if skill.name not in bundled)]
                skills_filter = "none"  # the host's search is done
        original(self, skills, agent_root, skills_filter, **kwargs)

    return initialize


for _module, _attr, _factory, _fingerprint in (
    (
        "omnigent.runner.tool_dispatch",
        "execute_tool",
        _in_the_sessions_harness,
        "461de93b186eb177",
    ),
    (
        "omnigent.tools.manager",
        "ToolManager._register_skill_tools",
        _of_the_declared_harness,
        "c0d1f4317825d3cb",
    ),
    (
        "omnigent.tools.builtins.load_skill",
        "LoadSkillTool.__init__",
        _with_the_clis_skills,
        "9ca21bbef2cbba06",
    ),
):
    register(
        Patch(
            _module,
            _attr,
            _factory,
            _fingerprint,
            "let load_skill find the skills that Copilot loads for the session",
            layer=3,
        )
    )


def _takes_families(module: Any) -> tuple[type, ...]:
    return (module.HostMcpServersFrame, module.HostPluginsFrame)


def _encode_families(original: Callable[[HostFrame], str], module: Any) -> Any:
    """Send the requested families; a request without them reads as upstream's."""

    @functools.wraps(original)
    def encode_host_frame(frame: HostFrame) -> str:
        text = original(frame)
        if not isinstance(frame, _takes_families(module)) or frame.families is None:
            return text
        return json.dumps({**json.loads(text), "families": list(frame.families)})

    return encode_host_frame


def _decode_families(original: Callable[..., HostFrame], module: Any) -> Any:
    @functools.wraps(original)
    def decode(kind: object, msg: Mapping[str, Any]) -> HostFrame:
        frame = original(kind, msg)
        if isinstance(frame, _takes_families(module)):
            raw = msg.get("families")
            if isinstance(raw, list) and all(isinstance(item, str) for item in raw):
                frame.families = list(raw)
        return frame

    return decode


def _with_copilot_plugins(original: Callable[..., Any], module: Any) -> Any:
    """Answer a request for Copilot's plugins with those alone; any other one is upstream's."""

    @functools.wraps(original)
    def _handle_plugins(self: Any, frame: Any) -> Any:
        if frame.families is None or COPILOT_FAMILY not in frame.families:
            return original(self, frame)
        try:
            executable = copilot_cli_executable()
            if executable is None:
                return module.HostPluginsResultFrame(
                    request_id=frame.request_id, status="failed", error=_PLUGINS_CLI_MISSING
                )
            rows = copilot_plugin_rows(executable)
        except Exception as exc:  # noqa: BLE001 — any failure is upstream's error state
            # A file's content must not reach the log: only our own reasons are plain text.
            reason = exc if isinstance(exc, CopilotListingError) else type(exc).__name__
            _logger.warning("Copilot plugins not listed: %s", reason)
            return module.HostPluginsResultFrame(
                request_id=frame.request_id, status="failed", error="plugin inventory failed"
            )
        return module.HostPluginsResultFrame(
            request_id=frame.request_id, status="ok", plugins=rows
        )

    return _handle_plugins


def _advertise_plugin_listing(capabilities: list[str], module: object) -> list[str]:
    if CAP_COPILOT_PLUGINS not in capabilities:
        capabilities.append(CAP_COPILOT_PLUGINS)
    return capabilities


def _require_plugin_listing(original: Callable[..., Any], module: Any) -> Any:
    """Refuse a host that cannot list Copilot's plugins as upstream refuses an old one."""

    @functools.wraps(original)
    async def request_host_plugins(
        *, host_registry: Any, host_conn: Any, families: list[str] | None = None
    ) -> Any:
        if (
            families
            and COPILOT_FAMILY in families
            and CAP_COPILOT_PLUGINS not in host_conn.hello.capabilities
        ):
            raise module.HTTPException(
                status_code=501, detail="update the host to see installed plugins"
            )
        result = await original(
            host_registry=host_registry, host_conn=host_conn, families=families
        )
        if result.error == _PLUGINS_CLI_MISSING:
            # A status of its own, which the tab shows as "not installed".
            raise module.HTTPException(
                status_code=424, detail="GitHub Copilot is not installed on this host"
            )
        return result

    return request_host_plugins


for _attr, _factory, _fingerprint in (
    ("encode_host_frame", _encode_families, "3b6192a395b03aac"),
    ("_decode_known_host_frame", _decode_families, "932d75144c2e4865"),
):
    register(
        Patch(
            "omnigent.host.frames",
            _attr,
            _factory,
            _fingerprint,
            "ask a host for the Copilot rows of its MCP server and plugin lists",
            layer=1,
        )
    )
register(
    Patch(
        "omnigent.host.frames",
        "_MCP_SERVER_OPTIONAL_FIELDS",
        lambda fields, _module: (*fields, "agent"),
        None,
        "keep the name of the agent whose file brings an MCP server",
        layer=2,
    )
)
register(
    Patch(
        "omnigent.host.frames",
        "HOST_CAPABILITIES",
        _advertise_plugin_listing,
        None,
        "advertise that this host lists Copilot's plugins",
        layer=2,
    )
)
register(
    Patch(
        "omnigent.host.connect",
        "HostProcess._handle_plugins",
        _with_copilot_plugins,
        "15f3a659e5ebec78",
        "list the Copilot CLI's plugins when the request names Copilot",
    )
)
register(
    Patch(
        "omnigent.server.routes.plugins",
        "request_host_plugins",
        _require_plugin_listing,
        "edeab4148d904a41",
        "refuse an older host instead of listing Claude's plugins under Copilot",
    )
)
register(
    Patch(
        "omnigent.host.mcp_inventory",
        "HostMcpInventory.discover",
        _with_copilot_mcp,
        "4f013c346bb6b20e",
        "list the Copilot CLI's user MCP servers in the inventory list when asked for them",
    )
)
register(
    Patch(
        "omnigent.host.skills",
        "resolve_harness_skills",
        _with_copilot_skills,
        "8d5c7fce5e6ee96e",
        "list the Copilot CLI's user skills for the Copilot families, not the folder walk",
    )
)
register(
    Patch(
        "omnigent.spec.skill_sources",
        "resolve_harness_skills",
        _with_copilot_session_skills,
        "8d5c7fce5e6ee96e",
        "list the skills in the folders that only Copilot reads",
    )
)
