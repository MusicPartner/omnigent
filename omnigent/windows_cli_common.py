"""Windows gate for native harness commands: psmux plus the per-harness check."""

from __future__ import annotations

import functools
from collections.abc import Callable
from typing import Any

import click

# Harnesses whose CLI command attaches the local console (termios, SIGWINCH).
_LOCAL_ATTACH_HARNESSES = frozenset({"claude", "codex", "copilot"})


def local_attach_unsupported_message(harness: str) -> str:
    """Return the refusal shown when a CLI console attach is asked for on Windows."""
    return (
        f"The native {harness} terminal cannot attach this console on Windows yet. "
        "Start the session from the web UI and use its terminal."
    )


def _psmux_supported() -> bool:
    # Imported per call: every `omni` command loads this module, few need the terminal code.
    from omnigent.terminals import psmux

    return psmux.native_terminal_supported()


def wrap_reject_native(module: Any, original: Callable[[str], None]) -> Callable[[str], None]:
    """Let native harness commands run on Windows when psmux and the harness gate allow."""

    def reject_native_on_windows(harness: str) -> None:
        # Upstream rejects every Windows launch; skip it only when psmux can host the terminal.
        if not (module.IS_WINDOWS and _psmux_supported()):
            original(harness)
        from omnigent.native import windows_harness_gate

        reason = windows_harness_gate.native_harness_unavailable_reason(
            f"{harness}-native", windows=module.IS_WINDOWS
        )
        if reason:
            raise click.ClickException(reason)
        if module.IS_WINDOWS and harness in _LOCAL_ATTACH_HARNESSES:
            raise click.ClickException(local_attach_unsupported_message(harness))

    return reject_native_on_windows


def wrap_resolve_hook_for_key(original: Callable[..., Any]) -> Callable[..., Any]:
    """Refuse resuming a native session in this console, before a server starts."""

    @functools.wraps(original)
    def resolve_hook_for_key(key: str, hook: str) -> Any:
        if hook == "run_native" and key in _LOCAL_ATTACH_HARNESSES:
            from omnigent import cli_common

            cli_common.reject_native_on_windows(key)
        return original(key, hook)

    return resolve_hook_for_key


def wrap_dispatch_native_terminal(original: Callable[..., bool]) -> Callable[..., bool]:
    """Refuse ``omni run --harness claude-native`` like ``omni claude``, before a server starts."""

    @functools.wraps(original)
    def dispatch(*, harness: str, **options: Any) -> bool:
        from omnigent import cli_common
        from omnigent.native.native_coding_agents import native_coding_agent_for_harness

        agent = native_coding_agent_for_harness(harness)
        if agent is not None and agent.key in _LOCAL_ATTACH_HARNESSES:
            cli_common.reject_native_on_windows(agent.key)
        return original(harness=harness, **options)

    return dispatch
