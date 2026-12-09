"""Pi plugin commands on Windows: a generated extension instead of prompt files."""

from __future__ import annotations

import functools
from collections.abc import Callable
from typing import Any

from omnigent._fork.patches import Patch, register

_MODULE = "omnigent.inner.pi_claude_plugins"


def _dispatch(original: Any, windows_wrapper: Callable[[], Any]) -> Any:
    """Install a wrapper on every platform; only Windows calls the replacement."""
    replacement: list[Any] = []

    @functools.wraps(original)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        from omnigent._platform import IS_WINDOWS

        if not IS_WINDOWS:
            return original(*args, **kwargs)
        if not replacement:
            replacement.append(windows_wrapper())
        return replacement[0](*args, **kwargs)

    return wrapper


def _write_command(original: Any, module: Any) -> Any:
    def windows() -> Any:
        from omnigent.inner import pi_plugin_commands_windows

        return pi_plugin_commands_windows.wrap_write_command(module, original)

    return _dispatch(original, windows)


def _add_resources(original: Any, module: Any) -> Any:
    def windows() -> Any:
        from omnigent.inner import pi_plugin_commands_windows

        return pi_plugin_commands_windows.wrap_add_claude_plugin_resources(module, original)

    return _dispatch(original, windows)


def _plugins_os(original: Any, module: Any) -> Any:  # noqa: ARG001
    from omnigent._platform import IS_WINDOWS

    if not IS_WINDOWS:
        return original
    from omnigent.inner import pi_plugin_commands_windows

    return pi_plugin_commands_windows.proxy_os(original)


register(
    Patch(
        _MODULE,
        "os",
        _plugins_os,
        None,  # module proxy; its call site is pinned in tests/test_fork_patch_guards.py
        "let upstream write Claude plugin commands on Windows; the wrapped writer records them",
    )
)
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
        "09ac853c157870cc",
        "register Claude plugin commands through a generated Pi extension",
    )
)
