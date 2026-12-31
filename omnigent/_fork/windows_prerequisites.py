"""The ``omni prerequisites`` command and the Windows prerequisites step in ``omni setup``."""

# ruff: noqa: ARG001

from __future__ import annotations

from typing import Any

from omnigent._fork.patches import Patch, register, replaces_upstream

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


@replaces_upstream
def _tmux_dependency_problem(original: Any, module: Any) -> Any:
    def _tmux_dependency_problem() -> str | None:
        """Report a missing or outdated psmux where it is the host's multiplexer."""
        from omnigent.native import mux

        if not mux._HOST_MUX_IS_WINDOWS:
            return original()
        from omnigent.windows_prerequisites import check_prerequisite

        psmux = check_prerequisite("psmux")
        if not psmux.needs_attention:
            return None
        return (
            "The terminals of Claude Code, Codex and GitHub Copilot need psmux "
            f"{psmux.minimum} or newer; it is {psmux.state} ({psmux.hint})."
        )

    return _tmux_dependency_problem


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
        "3c98c84eafaa4eb7",
        "show the Windows prerequisites step before the setup harness picker",
    )
)
register(
    Patch(
        "omnigent.cli_config",
        "_tmux_dependency_problem",
        _tmux_dependency_problem,
        "61c04738f1315934",
        "setup checks for psmux, the multiplexer Windows launches use",
    )
)
