"""Copilot CLI's user-level MCP servers, skills and plugins for the host inventory.

The Copilot SDK and the Copilot CLI (``acp:copilot-cli``) keep configuration in
``$COPILOT_HOME`` (default ``~/.copilot``). The family asks the CLI for it with
``mcp``, ``skill`` and ``plugin`` ``list --json`` and reports it in the shapes the
other families use. Builtin, project and workspace entries are left out: the CLI
ships them, or they belong to one checkout rather than to the user.

A missing or failing CLI yields an empty family and a plain reason; it never
fails the whole inventory.
"""

# ruff: noqa: ARG001

from __future__ import annotations

import dataclasses
import functools
import json
import logging
import os
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable, Collection, Mapping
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
# Each listing starts the CLI (about 1 s here). The plugin page may run two inside a 15 s budget.
COPILOT_LISTING_TIMEOUT_S = 10.0
# Copilot's own sources: shipped with the CLI, or tied to one workspace.
_NOT_USER_SOURCES = frozenset({"builtin", "project", "workspace"})
_COPILOT_EXECUTABLE_NAME = "copilot"
_NOT_AVAILABLE = "GitHub Copilot skills not available: it is not installed on this host."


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
    # Inventory reads must not trigger self-updates or telemetry, regardless of the flag.
    env = {**os.environ, **COPILOT_PRIVACY_ENV, "COPILOT_AUTO_UPDATE": "false"}
    if not env.get("COPILOT_HOME"):
        env["COPILOT_HOME"] = str(Path.home() / ".copilot")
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
    from omnigent.host.mcp_inventory import ConfiguredMcpServer, _summary

    data = _run_listing(executable, "mcp", "list")
    servers = data.get("mcpServers") if isinstance(data, dict) else None
    if not isinstance(servers, dict):
        raise CopilotListingError("`copilot mcp list` returned unreadable output")
    out: list[ConfiguredMcpServer] = []
    for name, config in servers.items():
        if not isinstance(config, Mapping) or not _is_user_level(config):
            continue
        plugin = config.get("sourcePlugin")
        summary = _summary(
            name, config, COPILOT_FAMILY, plugin if isinstance(plugin, str) and plugin else None
        )
        if summary is not None:
            out.append(ConfiguredMcpServer(summary, config))
    return out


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
    from omnigent.host.plugins import MAX_PLUGIN_DESCRIPTION, MAX_PLUGIN_NAME, _text
    from omnigent.spec.types import SkillSpec

    if skills_filter == "none" or skills_filter == []:
        return []
    data = _run_listing(executable, "skill", "list")
    if not isinstance(data, list):
        raise CopilotListingError("`copilot skill list` returned unreadable output")
    wanted = set(skills_filter) if isinstance(skills_filter, list) else None
    out: list[SkillSpec] = []
    for entry in data:
        if not isinstance(entry, dict) or entry.get("enabled") is not True:
            continue
        if not _is_user_level(entry):
            continue
        name = _text(entry.get("name"), MAX_PLUGIN_NAME)
        if not name or (wanted is not None and name not in wanted):
            continue
        description = _text(entry.get("description"), MAX_PLUGIN_DESCRIPTION) or ""
        out.append(SkillSpec(name=name, description=description, content=""))
    return out


def copilot_plugin_rows(executable: str) -> list[dict[str, object]]:
    """Installed user plugins from ``copilot plugin list --json``, in the plugin inventory shape.

    The list has no per-plugin skills, so ``skills`` stays empty and ``has_hooks`` and
    ``has_commands`` report false. MCP servers are attributed through each server's
    ``sourcePlugin``; when that listing fails the plugins are still reported.
    """
    from omnigent.host.plugins import MAX_PLUGIN_ITEMS, MAX_PLUGIN_NAME, MAX_PLUGINS, _text
    from omnigent.spec.skill_sources import _plugin_asset_id

    data = _run_listing(executable, "plugin", "list")
    if not isinstance(data, list):
        raise CopilotListingError("`copilot plugin list` returned unreadable output")
    plugins = [
        entry
        for entry in data
        if isinstance(entry, dict) and isinstance(entry.get("name"), str) and _is_user_level(entry)
    ][:MAX_PLUGINS]
    if not plugins:
        return []
    try:
        servers = copilot_mcp_servers(executable)
    except CopilotListingError as exc:
        _logger.warning("Copilot plugin MCP servers not attributed: %s", exc)
        servers = []
    servers_by_plugin: dict[str, list[str]] = {}
    for server in servers:
        plugin = server.summary.get("plugin")
        if plugin is not None:
            servers_by_plugin.setdefault(plugin, []).append(server.summary["name"])
    rows: list[dict[str, object]] = []
    for entry in plugins:
        raw_name = str(entry["name"])
        name = _text(raw_name, MAX_PLUGIN_NAME)
        if not name:
            continue
        marketplace = _text(entry.get("marketplace"), MAX_PLUGIN_NAME) or ""
        key = f"{name}@{marketplace}"
        # The raw name keys the attribution lookup; the row carries sanitized names.
        server_names = servers_by_plugin.get(raw_name, [])[:MAX_PLUGIN_ITEMS]
        rows.append(
            {
                "id": _plugin_asset_id(key, "plugin"),
                "harness": COPILOT_FAMILY,
                "name": name,
                "marketplace": marketplace,
                "version": _text(entry.get("version"), MAX_PLUGIN_NAME),
                "description": None,
                "enabled": entry.get("enabled") is True,
                "skills": [],
                "skill_entries": [],
                "mcp_servers": [_text(item, MAX_PLUGIN_NAME) or "" for item in server_names],
                "mcp_entries": [
                    {
                        "id": _plugin_asset_id(key, "mcp", item),
                        "name": _text(item, MAX_PLUGIN_NAME) or "",
                    }
                    for item in server_names
                ],
                "has_hooks": False,
                "has_commands": False,
            }
        )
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
                rows = [s.summary for s in _listing_or_empty("MCP servers", copilot_mcp_servers)]
                cache.cached = (time.monotonic() + module.MCP_INVENTORY_CACHE_TTL_SECONDS, rows)
            copilot = [dict(row) for row in cache.cached[1]]
        overlay = module._auth_status_overlay()
        return [*servers, *module.apply_enabled_status(module.apply_auth_status(copilot, overlay))]

    return discover


def _with_copilot_plugins(
    original: Callable[[Collection[str]], list[dict[str, object]]], module: object
) -> object:
    @functools.wraps(original)
    def discover_plugins(families: Collection[str] = ("claude",)) -> list[dict[str, object]]:
        from omnigent.host.plugins import MAX_PLUGINS

        plugins = [*original(families)]
        if COPILOT_FAMILY in families:
            plugins.extend(_listing_or_empty("plugins", copilot_plugin_rows))
        return plugins[:MAX_PLUGINS]

    return discover_plugins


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


def _with_copilot_terminal_skills(
    original: Callable[[SkillSourceContext, str | None], list[SkillSpec]], module: object
) -> object:
    """Add the folders that only Copilot reads, and name each skill as its terminal does."""

    @functools.wraps(original)
    def resolve_harness_skills(ctx: SkillSourceContext, harness: str | None) -> list[SkillSpec]:
        from omnigent.spec.parser import _discover_skills, skill_matches_names
        from omnigent.spec.repo_scope import repo_scope_dirs

        skills = original(ctx, harness)
        if harness_entry(harness) != ("copilot", "terminal") or ctx.skills_filter == "none":
            return skills
        # Copilot stops at the repository root; above it, anyone on the PC may own the folder.
        folders = [
            folder / ".github" / "skills"
            for root in ctx.roots
            for folder in repo_scope_dirs(root, outside_repo="self")
        ]
        folders.append(Path(copilot_listing_env()["COPILOT_HOME"]) / "skills")
        wanted = ctx.skills_filter if isinstance(ctx.skills_filter, list) else None
        for skill in (
            found for folder in folders for found in _discover_skills(folder, skipped=[])
        ):
            if skill.user_invocable and (wanted is None or skill_matches_names(skill, wanted)):
                skills.append(skill)
        # Copilot takes the name in the file, not the one of its folder. The first one wins.
        named: dict[str, SkillSpec] = {}
        for skill in skills:
            name = skill.display_name or skill.name
            named.setdefault(name, dataclasses.replace(skill, name=name, display_name=None))
        return list(named.values())

    return resolve_harness_skills


def _encode_families(original: Callable[[HostFrame], str], module: Any) -> Any:
    """Send the requested families; a request without them reads as upstream's."""

    @functools.wraps(original)
    def encode_host_frame(frame: HostFrame) -> str:
        text = original(frame)
        inventory = (module.HostPluginsFrame, module.HostMcpServersFrame)
        if not isinstance(frame, inventory) or frame.families is None:
            return text
        return json.dumps({**json.loads(text), "families": list(frame.families)})

    return encode_host_frame


def _decode_families(original: Callable[..., HostFrame], module: Any) -> Any:
    @functools.wraps(original)
    def decode(kind: object, msg: Mapping[str, Any]) -> HostFrame:
        frame = original(kind, msg)
        if isinstance(frame, (module.HostPluginsFrame, module.HostMcpServersFrame)):
            raw = msg.get("families")
            if isinstance(raw, list) and all(isinstance(item, str) for item in raw):
                frame.families = list(raw)
        return frame

    return decode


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
            "ask a host for the Copilot rows of its plugin and MCP server lists",
            layer=1,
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
        "omnigent.host.plugins",
        "discover_plugins",
        _with_copilot_plugins,
        "5cd6001a1250141c",
        "list the Copilot CLI's user plugins when the plugins request asks for them",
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
        _with_copilot_terminal_skills,
        "8d5c7fce5e6ee96e",
        "list the skills in the folders that only Copilot's terminal reads",
    )
)
