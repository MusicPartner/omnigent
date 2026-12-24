"""Pi on Windows: plugin commands as a generated extension, the executor's token helper."""

# ruff: noqa: ARG001

from __future__ import annotations

import functools
from collections.abc import Callable
from typing import Any

from omnigent._fork.patches import Patch, register, replaces_upstream

_MODULE = "omnigent.inner.pi_claude_plugins"
_PI = "omnigent.inner.pi_executor"


def _is_windows(original: Any, module: Any) -> bool:
    from omnigent._platform import IS_WINDOWS

    return IS_WINDOWS


@replaces_upstream
def _fetch_token(original: Any, module: Any) -> Any:
    from omnigent.inner import windows_pi

    return windows_pi.wrap_fetch_shell_command_token(module, original)


def _read_plugin_bytes(original: Any, module: Any) -> Any:
    from omnigent.inner import windows_pi

    return windows_pi.wrap_read_bytes_refusing_links(module, original)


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


def _plugins_os(original: Any, module: Any) -> Any:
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
register(
    Patch(
        _PI,
        "IS_WINDOWS",
        _is_windows,
        None,
        "expose the host platform flag the Pi Windows hooks read",
        create=True,
    )
)
register(
    Patch(
        _PI,
        "_fetch_shell_command_token",
        _fetch_token,
        "e98061079c07106a",
        "run the gateway auth helper without sh/killpg on Windows",
    )
)
register(
    Patch(
        _MODULE,
        "_read_bytes",
        _read_plugin_bytes,
        "79b17001da05afb3",
        "refuse symlinked Claude plugin metadata where O_NOFOLLOW is missing",
    )
)
