"""Windows gate for native harness commands: psmux plus the per-harness check."""

from __future__ import annotations

import functools
from collections.abc import Callable
from typing import Any

import click

# Harnesses whose CLI command attaches the local console.
_LOCAL_ATTACH_HARNESSES = frozenset({"claude", "codex", "copilot"})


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

        reason = windows_harness_gate.harness_unavailable_reason(
            f"{harness}-native", windows=module.IS_WINDOWS
        )
        if reason:
            raise click.ClickException(reason)

    return reject_native_on_windows


def wrap_attach_local_terminal(original: Callable[..., Any]) -> Callable[..., Any]:
    """Refuse the attach over the network on Windows: its console handling is POSIX-only."""

    @functools.wraps(original)
    async def attach(*_args: Any, **_options: Any) -> bool:
        raise click.ClickException(
            "This console can only show a terminal that runs on this computer. "
            "Use the session's terminal in the web UI."
        )

    return attach


def wrap_resolve_hook_for_key(original: Callable[..., Any]) -> Callable[..., Any]:
    """Refuse resuming a native session psmux cannot host, before a server starts."""

    @functools.wraps(original)
    def resolve_hook_for_key(key: str, hook: str) -> Any:
        if hook == "run_native" and key in _LOCAL_ATTACH_HARNESSES:
            from omnigent import cli_common

            cli_common.reject_native_on_windows(key)
        return original(key, hook)

    return resolve_hook_for_key


def wrap_dispatch_native_terminal(original: Callable[..., bool]) -> Callable[..., bool]:
    """Refuse what this computer cannot run before a server starts, like ``omni claude``."""

    @functools.wraps(original)
    def dispatch(*, harness: str, **options: Any) -> bool:
        from omnigent import cli_common
        from omnigent.native import windows_harness_gate
        from omnigent.native.native_coding_agents import native_coding_agent_for_harness

        agent = native_coding_agent_for_harness(harness)
        # A terminal's own command gives the reason; a harness without one has only this.
        reason = windows_harness_gate.harness_unavailable_reason(harness)
        if agent is None and reason:
            raise click.ClickException(reason)
        if agent is not None and agent.key in _LOCAL_ATTACH_HARNESSES:
            cli_common.reject_native_on_windows(agent.key)
        return original(harness=harness, **options)

    return dispatch
