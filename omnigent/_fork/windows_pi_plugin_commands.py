"""Pi plugin commands on Windows: a generated extension instead of prompt files."""

from __future__ import annotations

from typing import Any

from omnigent._fork.patches import Patch, register

_MODULE = "omnigent.inner.pi_claude_plugins"


def _write_command(original: Any, module: Any) -> Any:
    from omnigent._platform import IS_WINDOWS

    if not IS_WINDOWS:
        return original
    from omnigent.inner import pi_plugin_commands_windows

    return pi_plugin_commands_windows.wrap_write_command(module, original)


def _add_resources(original: Any, module: Any) -> Any:
    from omnigent._platform import IS_WINDOWS

    if not IS_WINDOWS:
        return original
    from omnigent.inner import pi_plugin_commands_windows

    return pi_plugin_commands_windows.wrap_add_claude_plugin_resources(module, original)


register(
    Patch(
        _MODULE,
        "_write_command",
        _write_command,
        "d60f71f21f6575ab",
        "record Claude plugin commands for the Pi extension: ':' is illegal in file names",
    )
)
register(
    Patch(
        _MODULE,
        "add_claude_plugin_resources",
        _add_resources,
        "9a75519b44fd649b",
        "register Claude plugin commands through a generated Pi extension",
    )
)
