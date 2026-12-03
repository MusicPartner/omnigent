"""Codex and Pi wrappers."""

# ruff: noqa: ARG001

from __future__ import annotations

from typing import Any

from omnigent._fork.patches import Patch, register

_PI = "omnigent.inner.pi_executor"
_NATIVE = "omnigent.harnesses.codex_native"


def _is_windows(original: Any, module: Any) -> bool:
    from omnigent._platform import IS_WINDOWS

    return IS_WINDOWS


def _fetch_token(original: Any, module: Any) -> Any:
    from omnigent.inner import windows_pi

    return windows_pi.wrap_fetch_shell_command_token(module, original)


def _read_plugin_bytes(original: Any, module: Any) -> Any:
    from omnigent.inner import windows_pi

    return windows_pi.wrap_read_bytes_refusing_links(module, original)


def _run_codex_native(original: Any, module: Any) -> Any:
    from omnigent.harnesses.codex_native import windows_native_patches

    return windows_native_patches.wrap_run_codex_native(module, original)


def _mcp_overrides(original: Any, module: Any) -> Any:
    from omnigent.harnesses.codex_native import windows_native_patches

    return windows_native_patches.wrap_codex_mcp_config_overrides(original)


def _reap(original: Any, module: Any) -> Any:
    from omnigent.harnesses.codex_native import windows_native_patches

    return windows_native_patches.wrap_reap_for_state_dir(module, original)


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
        "omnigent.inner.pi_claude_plugins",
        "_read_bytes",
        _read_plugin_bytes,
        "79b17001da05afb3",
        "refuse symlinked Claude plugin metadata where O_NOFOLLOW is missing",
    )
)
register(
    Patch(
        f"{_NATIVE}.main",
        "run_codex_native",
        _run_codex_native,
        "b6c08dc69c421df2",
        "fall back to the default codex command when none is given",
    )
)
register(
    Patch(
        f"{_NATIVE}.bridge",
        "codex_mcp_config_overrides",
        _mcp_overrides,
        "90bc722d40fd9c0e",
        "JSON-quote the MCP interpreter path so Windows backslashes survive",
    )
)
register(
    Patch(
        f"{_NATIVE}.process_registry",
        "reap_codex_native_processes_for_state_dir",
        _reap,
        "e1cfe0a8d91e51ae",
        "match and stop Windows app-servers by their private CODEX_HOME",
    )
)
