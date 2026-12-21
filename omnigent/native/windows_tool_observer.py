"""Windows/command-formatter layer over the shared tool-observer ``hook_settings``."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from omnigent.native import shell as native_shell
from omnigent.native.windows_python import windowless_python

HookSettings = Callable[..., dict[str, object]]


def with_command_formatter(upstream: HookSettings) -> HookSettings:
    """
    Wrap ``hook_settings`` so a harness can supply its own command formatter.

    POSIX callers that pass no formatter get *upstream* unchanged; Windows
    callers get Windows shell quoting, and a harness that needs a different
    transport (e.g. a literal argv array) passes ``command_formatter``.
    Extra upstream keywords are forwarded on POSIX only; the formatter path ignores them.

    :param upstream: The module's own ``hook_settings``.
    :returns: A ``hook_settings`` accepting an optional ``command_formatter``
        that maps the hook argv to a hook-settings dict, e.g.
        ``{"type": "command", "command": "..."}``.
    """

    def hook_settings(
        bridge_dir: Path,
        python: str,
        module: str,
        *,
        command_formatter: Callable[[list[str]], dict[str, object]] | None = None,
        **upstream_kwargs: object,
    ) -> dict[str, object]:
        """Use each harness's existing owned hook module and trust registration."""
        if command_formatter is None and not native_shell.IS_WINDOWS:
            return upstream(bridge_dir, python, module, **upstream_kwargs)
        parts = [python, "-I", "-m", module, "observe-tool", "--bridge-dir", str(bridge_dir)]
        command = (
            command_formatter(parts)
            if command_formatter is not None
            else {
                "type": "command",
                "command": native_shell.shell_join([windowless_python(python), *parts[1:]]),
            }
        )
        return {**command, "timeout": 3}

    return hook_settings
