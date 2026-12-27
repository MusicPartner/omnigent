"""Servers whose tools could pass as Omnigent's own stay off in a terminal session.

Codex, and Claude Code before 2.1.290, do not tell the policy hook which server a tool belongs
to. A server such as ``omnigent_`` can then give a tool exactly the full name of one of
Omnigent's, which the hook spares. The program's own switch leaves the server out for this
session; no file of the person or the project changes. The name ``omnigent`` itself needs no
switch: Omnigent's own server takes its place.

A start cannot see every server of Codex: a plugin or, before 0.149, a sub-agent's file
brings one along, a file can change later, and a company's file can force one on. So the
relay looks again when Codex's hook asks about one of Omnigent's tools.
"""

from __future__ import annotations

import functools
import json
import logging
import re
import sys
from collections.abc import Awaitable, Callable, Iterable, Iterator
from contextvars import ContextVar
from pathlib import Path
from typing import TYPE_CHECKING, Any

from omnigent._fork import launch_notes
from omnigent._fork.codex_server_switches import (
    complete_switches,
    project_servers,
    switched_off,
)
from omnigent._fork.patches import Patch, register

if TYPE_CHECKING:
    from omnigent.inner.terminal import TerminalInstance

_logger = logging.getLogger(__name__)
# 2.1.250 does not name the server yet; the versions between were not checked.
_CLAUDE_NAMES_THE_SERVER = "2.1.290"
# For the launch that runs now: what tells, at any time, which servers it left out.
_left_out: ContextVar[list[Callable[[], list[str]]] | None] = ContextVar(
    "omnigent_servers_left_out", default=None
)


def _codex_prefix(server: str) -> str:
    """What Codex puts before the names of the tools of *server*."""
    # It writes "_" for other characters and adds no second "mcp__".
    name = re.sub(r"\W", "_", server, flags=re.A).removeprefix("mcp__")
    return f"mcp__{name.rstrip('_')}__"


def _lookalikes(servers: Iterable[str]) -> list[str]:
    """The *servers* whose tools the hook could take for Omnigent's."""

    def looks_alike(server: str) -> bool:
        prefix = _codex_prefix(server)
        return server.startswith("omnigent_") or prefix.startswith("mcp__omnigent__")

    return sorted({name for name in servers if name != "omnigent" and looks_alike(name)})


def _note(servers: Iterable[str]) -> str:
    return (
        f"MCP server that is off in this session: {', '.join(servers)}. The name is too much like "
        "that of Omnigent's own server. Rename the server to use it here."
    )


def _leave_out(servers: list[str], left_out: Callable[[], list[str]] | None = None) -> None:
    """Say that *servers* are switched off; *left_out* names those that would run otherwise."""
    if servers:
        _logger.warning("%s", _note(servers))
        launch = _left_out.get()
        if launch is not None:
            launch.append(left_out or (lambda: servers))
        elif sys.stderr.isatty():
            # ``omnigent codex`` starts Codex itself; there is no chat yet to write to.
            print(_note(servers), file=sys.stderr)


def _without_lookalikes(
    original: Callable[..., Awaitable[None]], _module: Any
) -> Callable[..., Awaitable[None]]:
    @functools.wraps(original)
    async def spawn(self: Any, resolved_listen: str) -> None:
        from omnigent import mcp_disabled_servers as switches

        # Runs for every start, also the one without the person's own switches.
        launch_args, cwd = self._mcp_launch_context()
        cwd = cwd.absolute()
        overrides = (*switches.codex_config_overrides(launch_args), *self.config_overrides)

        def loaded() -> list[str]:
            """The lookalikes Codex would start now without us; it can trust the folder later."""
            home = self.codex_home.resolve()
            # A second start of the same launch has our switches already.
            off = switched_off(switches._codex_cli_overrides(overrides, home / "config.toml"))
            try:
                return _lookalikes(switches._codex_server_names(home, cwd, overrides, []) - off)
            except (OSError, ValueError, RuntimeError, RecursionError):
                _logger.warning("Could not read the names of Codex's MCP servers", exc_info=True)
                return []

        servers = sorted({*loaded(), *_lookalikes(project_servers(cwd))})
        _leave_out(servers, loaded)
        off = switches._codex_disable_overrides(
            servers, overrides, self.codex_home / "config.toml"
        )
        if off:
            self.config_overrides = [*(o for o in self.config_overrides if o not in off), *off]
        self.config_overrides = complete_switches(
            self.config_overrides, self.codex_home, cwd, launch_args
        )
        await original(self, resolved_listen)

    return spawn


def _keys(value: object) -> Iterator[str]:
    """Every key in parsed JSON; a plugin's file may list its servers at the top."""
    if isinstance(value, dict):
        yield from value
    for item in value.values() if isinstance(value, dict) else ():
        yield from _keys(item)


def _codex_servers(bridge_dir: Path) -> Iterator[str]:
    """The names of the servers that the files of a running Codex session can bring now."""
    from omnigent import mcp_disabled_servers as switches
    from omnigent.harnesses.codex_native.bridge import (
        codex_home_for_bridge_dir,
        read_bridge_state,
    )

    home = codex_home_for_bridge_dir(bridge_dir).resolve()
    state = read_bridge_state(bridge_dir)
    cwd = Path(state.cwd if state and state.cwd else home).absolute()
    yield from switches._codex_server_names(home, cwd, (), [])
    for plugin in home.glob("plugins/cache/*/*/*"):
        paths = [*plugin.glob("*.json"), *plugin.glob(".*/*.json")]
        for path in paths:
            try:
                content = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue  # Codex cannot read it either.
            yield from _keys(content)
            elsewhere = content.get("mcpServers") if isinstance(content, dict) else None
            if isinstance(elsewhere, str) and (plugin / elsewhere) not in paths:
                paths.append(plugin / elsewhere)
    # Codex 0.137 to 0.148 starts the servers of a sub-agent's file; later ones ignore them.
    for folder in (home, *(parent / ".codex" for parent in (cwd, *cwd.parents))):
        for path in folder.glob("agents/**/*.toml"):
            servers = switches._read_codex_config(path, []).get("mcp_servers")
            yield from servers if isinstance(servers, dict) else ()


# Every name that a session's files had when a tool call was judged: Codex keeps a server
# running when its entry is taken out again.
_seen: dict[Path, set[str]] = {}


def codex_server_could_offer(tool: str, bridge_dir: Path) -> bool:
    """Whether a server other than Omnigent's could give a tool the full name *tool*.

    A server that the launch left out counts too. Omnigent's tool is then judged twice, the
    first time by its full name: an allowlist with only ``github__*`` refuses it until the
    server is renamed.
    """
    seen = _seen.setdefault(bridge_dir, set())
    try:
        seen.update(_codex_servers(bridge_dir))
        return any(
            name != "omnigent" and tool.startswith(_codex_prefix(name)) for name in tuple(seen)
        )
    except (OSError, ValueError, RuntimeError, RecursionError):
        _logger.warning("Could not read the names of Codex's MCP servers", exc_info=True)
        return True


def _agent_servers(cwd: Path, env: dict[str, str]) -> Iterator[str]:
    """The servers that Claude's sub-agent files bring along."""
    import yaml

    from omnigent.mcp_disabled_servers import _claude_project_directories
    from omnigent.runner.memory_guidance import _claude_config_dir

    folders = [folder / ".claude" for folder in _claude_project_directories(cwd)]
    for folder in (*folders, _claude_config_dir(cwd, env)):
        for path in folder.glob("agents/**/*.md"):
            try:
                header = yaml.safe_load(path.read_text(encoding="utf-8").split("---", 2)[1])
            except (OSError, ValueError, IndexError, yaml.YAMLError):
                continue
            servers = header.get("mcpServers") if isinstance(header, dict) else None
            for entry in servers if isinstance(servers, list) else [servers]:
                if isinstance(entry, dict):
                    yield from map(str, entry)


def deny_lookalikes(instance: TerminalInstance, bridge_dir: Path) -> list[str]:
    """Deny the servers in the settings file of an older Claude Code; return their names."""
    from omnigent._fork.claude_skill_shell import is_claude_since
    from omnigent.harnesses.claude_native import bridge
    from omnigent.host.harness_startup import env_wrapper_launch
    from omnigent.inner.terminal import terminal_pane_environment
    from omnigent.mcp_disabled_servers import _claude_allowlisted_servers
    from omnigent.mcp_inheritance import McpInheritance

    path = bridge_dir / bridge._INVOCATION_SETTINGS_FILE
    if instance.os_env is None or not path.is_file():
        return []
    settings = json.loads(path.read_text(encoding="utf-8"))
    # Registered together with the policy hooks, only for a session that has a server.
    if "PermissionRequest" not in settings.get("hooks", {}):
        return []
    env = terminal_pane_environment(
        inherit_env=instance.inherit_env,
        env=instance.env,
        env_unset=instance.env_unset,
        sandbox_policy=instance.sandbox_policy,
    )
    command, args, cwd = instance.command, instance.args, instance.os_env.cwd
    if wrapped := env_wrapper_launch(command, args, env):
        command, args, cwd = wrapped.command, wrapped.args, cwd / (wrapped.chdir or "")
        env |= wrapped.environment.variables
    if is_claude_since(command, _CLAUDE_NAMES_THE_SERVER):
        return []
    configured = _claude_allowlisted_servers(cwd, McpInheritance(), env, (), args)
    servers = _lookalikes([*(name for name, _config in configured), *_agent_servers(cwd, env)])
    if servers:
        denied = settings.get("deniedMcpServers", [])
        settings["deniedMcpServers"] = [*denied, *({"serverName": name} for name in servers)]
        bridge._write_json_file(path, settings)
    return servers


def _prepare(
    original: Callable[..., Awaitable[None]], module: Any
) -> Callable[..., Awaitable[None]]:
    @functools.wraps(original)
    async def prepare(instance: TerminalInstance, *, bridge_dir: Path, **options: Any) -> None:
        _leave_out(
            await module._run_claude_settings_step(
                functools.partial(deny_lookalikes, instance, bridge_dir)
            )
        )
        await original(instance, bridge_dir=bridge_dir, **options)

    return prepare


def _telling_the_person(
    original: Callable[..., Awaitable[Any]], _module: Any
) -> Callable[..., Awaitable[Any]]:
    @functools.wraps(original)
    async def launch(ctx: Any) -> Any:
        launch: list[Callable[[], list[str]]] = []
        token = _left_out.set(launch)
        try:
            view = await original(ctx)
        finally:
            _left_out.reset(token)

        async def tell() -> None:
            servers = sorted({name for left_out in launch for name in left_out()})
            if servers:
                await launch_notes.post_note(
                    ctx.server_client,
                    ctx.session_id,
                    code="mcp_server_name_reserved",
                    note=_note(servers),
                    about=",".join(servers),
                )

        if launch:
            launch_notes.hold(ctx.session_id, "mcp_server_name_reserved", tell)
        return view

    return launch


register(
    Patch(
        "omnigent.harnesses.codex_native.app_server",
        "CodexNativeAppServer._spawn_app_server_process",
        _without_lookalikes,
        "b236ef03aff3f51b",
        "leave out servers whose tools Codex's hook cannot tell from Omnigent's",
        layer=1,
    )
)
register(
    Patch(
        "omnigent.harnesses.claude_native.caller_settings",
        "prepare_claude_caller_settings",
        _prepare,
        "3fdeb10261e8e457",
        "leave out servers whose tools an older Claude's hook cannot tell from Omnigent's",
        layer=1,
    )
)
for _attr, _fingerprint in (
    ("_launch_codex", "bf7c753891bee26f"),
    ("_launch_claude", "b7d8bee39bec826b"),
):
    register(
        Patch(
            "omnigent.runner.native.orchestration",
            _attr,
            _telling_the_person,
            _fingerprint,
            "tell the person which MCP server was left out and that a rename solves it",
        )
    )
