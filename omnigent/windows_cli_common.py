"""Windows gate for native harness commands: psmux plus the per-harness check."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import click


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

    return reject_native_on_windows
