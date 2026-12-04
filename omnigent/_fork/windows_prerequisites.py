"""The ``omni prerequisites`` command and the Windows prerequisites step in ``omni setup``."""

# ruff: noqa: ARG001

from __future__ import annotations

from typing import Any

from omnigent._fork.patches import Patch, register

_CLI = "omnigent.cli"


def _prerequisites_command(original: Any, module: Any) -> Any:
    # psmux and winget are Windows prerequisites; other platforms keep upstream's commands.
    if not module.IS_WINDOWS:
        return None
    from omnigent import windows_prerequisites_cli

    return windows_prerequisites_cli.register_command(module.cli)


def _configure_harnesses(original: Any, module: Any) -> Any:
    def _run_configure_harnesses_interactive() -> None:
        """Offer to fix missing Windows prerequisites, then run the harness picker."""
        if module.IS_WINDOWS:
            from omnigent import windows_prerequisites_cli

            windows_prerequisites_cli.run_setup_step()
        original()

    return _run_configure_harnesses_interactive


register(
    Patch(
        _CLI,
        "prerequisites_command",
        _prerequisites_command,
        None,
        "register `omni prerequisites` on the root command group",
        create=True,
    )
)
register(
    Patch(
        _CLI,
        "_run_configure_harnesses_interactive",
        _configure_harnesses,
        "33606e6f76520784",
        "show the Windows prerequisites step before the setup harness picker",
    )
)
