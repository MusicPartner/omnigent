"""Windows gate for native harness commands: psmux plus the per-harness check."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import click

# Harnesses whose CLI command attaches the local console (termios, SIGWINCH).
_LOCAL_ATTACH_HARNESSES = frozenset({"claude", "codex", "antigravity"})


def local_attach_unsupported_message(harness: str) -> str:
    """Return the refusal shown when a CLI console attach is asked for on Windows."""
    return (
        f"`omni {harness}` cannot attach this console on Windows yet. "
        "Start the session from the web UI and use its terminal."
    )


def wrap_reject_native(module: Any, original: Callable[[str], None]) -> Callable[[str], None]:
    """Let native harness commands run on Windows when psmux and the harness gate allow."""

    def reject_native_on_windows(harness: str) -> None:
        # Upstream rejects every Windows launch; skip it only when psmux can host the terminal.
        if not (module.IS_WINDOWS and module.native_terminal_supported()):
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


def wrap_antigravity_launch(_module: Any, original: Callable[..., Any]) -> Callable[..., Any]:
    """Refuse the antigravity CLI attach on Windows before any session is created."""

    def run_antigravity_native(*args: Any, **kwargs: Any) -> Any:
        from omnigent import _platform

        if _platform.IS_WINDOWS:
            raise click.ClickException(local_attach_unsupported_message("antigravity"))
        return original(*args, **kwargs)

    return run_antigravity_native
