"""An MCP server that a Codex launch switches off is off, and the launch is valid, in any folder.

``mcp_servers.<name>.enabled=false`` is complete only next to the server's own entry. Codex
reads a project's file only in a folder it trusts, and never when it checks a change to its
settings, such as the trust of our policy hook. Where the switch stands alone, Codex exits at
the start or refuses that trust, and the session runs without policies. So a switch for a
server that only a project defines also says how the server is reached, with a value that leads
nowhere. It must be the project's own kind: Codex refuses a server with both.
"""

from __future__ import annotations

import functools
import os
from collections.abc import Awaitable, Callable, Iterable, Sequence
from pathlib import Path
from typing import Any

from omnigent._fork.patches import Patch, register

_NOWHERE = {"command": "off", "url": "http://off.invalid"}


def _servers(config: dict[str, Any]) -> dict[str, dict[str, Any]]:
    servers = config.get("mcp_servers")
    items = servers.items() if isinstance(servers, dict) else ()
    return {name: server for name, server in items if isinstance(server, dict)}


def _reachable(config: dict[str, Any]) -> dict[str, str]:
    """The servers in *config* that say how they are reached, each with the key that does."""
    return {
        name: key for name, server in _servers(config).items() for key in _NOWHERE if key in server
    }


def switched_off(cli: dict[str, Any]) -> set[str]:
    """The servers that the command line *cli* switches off."""
    return {name for name, server in _servers(cli).items() if server.get("enabled") is False}


def project_servers(cwd: Path) -> dict[str, str]:
    """The servers that project files bring in *cwd*, whether or not Codex trusts the folder.

    Codex trusts a new folder by itself when a thread that may write there starts.
    """
    from omnigent import mcp_disabled_servers as switches

    found: dict[str, str] = {}
    for folder in (cwd, *cwd.parents):
        config = switches._read_codex_config(folder / ".codex" / "config.toml", [])
        found = {**_reachable(config), **found}
    return found


def complete_switches(
    overrides: Iterable[str], codex_home: Path, cwd: Path, launch_args: Sequence[str] = ()
) -> list[str]:
    """Return *overrides* so that each server they switch off is valid without a project file."""
    import tomlkit

    from omnigent import mcp_disabled_servers as switches
    from omnigent.harnesses.codex_native.launch_args import codex_config_overrides

    overrides = list(overrides)
    config_path = codex_home / "config.toml"
    cli = switches._codex_cli_overrides(
        (*codex_config_overrides(launch_args), *overrides), config_path
    )
    alone = switched_off(cli) - _reachable(cli).keys()
    if not alone:
        return overrides
    always_read = [config_path]
    if os.name == "posix":
        always_read += [switches.CODEX_SYSTEM_CONFIG_PATH, switches.CODEX_MANAGED_CONFIG_PATH]
    for path in always_read:
        alone -= _reachable(switches._read_codex_config(path, [])).keys()
    missing = {name: key for name, key in project_servers(cwd).items() if name in alone}
    if all(switches._TOML_BARE_KEY.fullmatch(name) for name in missing):
        return [
            *overrides,
            *(f'mcp_servers.{name}.{key}="{_NOWHERE[key]}"' for name, key in missing.items()),
        ]
    # Codex splits a dotted path literally, so another name needs the whole table.
    for name, key in missing.items():
        cli["mcp_servers"][name][key] = _NOWHERE[key]
    table = tomlkit.inline_table()
    table.update(cli["mcp_servers"])
    return [*overrides, f"mcp_servers={table.as_string()}"]


def _in_sdk_session(
    original: Callable[..., Awaitable[Any]], _module: Any
) -> Callable[..., Awaitable[Any]]:
    @functools.wraps(original)
    async def spawn(self: Any, overrides: Sequence[str], proc_env: dict[str, str]) -> Any:
        cwd = Path(self._cwd or os.getcwd()).resolve()
        completed = complete_switches(overrides, self._codex_home_dir, cwd)
        return await original(self, completed, proc_env)

    return spawn


register(
    Patch(
        "omnigent.inner.codex_executor",
        "_CodexAppServerSession._spawn_and_initialize",
        _in_sdk_session,
        "d6c9657484339691",
        "keep Codex's settings valid when a project's MCP server is switched off",
        layer=1,
    )
)
