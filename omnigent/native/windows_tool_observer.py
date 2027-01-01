"""Windows/command-formatter layer over the shared tool-observer ``hook_settings``."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from omnigent.inner.codex_windows_env import codex_hook_command_line
from omnigent.native import shell as native_shell
from omnigent.native.windows_python import windowless_python

HookSettings = Callable[..., dict[str, object]]
_CODEX_HOOK_MODULE = "omnigent.harnesses.codex_native.hook"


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
        if command_formatter is not None:
            command = command_formatter(parts)
        elif module == _CODEX_HOOK_MODULE:
            # Codex runs hooks under PowerShell, which rejects a quoted program path.
            # ``-X utf8`` keeps non-ASCII tool input intact (``-I`` ignores ``PYTHONUTF8``).
            command = {
                "type": "command",
                "command": codex_hook_command_line([python, "-X", "utf8", *parts[1:]]),
            }
        else:
            line = native_shell.shell_join([windowless_python(python), *parts[1:]])
            command = {"type": "command", "command": line}
        return {**command, "timeout": 3}

    return hook_settings
