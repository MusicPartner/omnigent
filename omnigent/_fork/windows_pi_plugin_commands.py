"""Pi on Windows: link checks on Claude plugin metadata, the executor's token helper."""

# ruff: noqa: ARG001

from __future__ import annotations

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
