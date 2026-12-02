"""Wrappers for codex-native entry points: command default, MCP config quoting, reaper."""

from __future__ import annotations

import functools
import inspect
import json
from collections.abc import Callable
from typing import Any

_COMMAND_PREFIX = 'mcp_servers.omnigent.command="'
_ARGS_PREFIX = "mcp_servers.omnigent.args="


def wrap_run_codex_native(module: Any, original: Callable[..., Any]) -> Callable[..., Any]:
    """Fall back to the default Codex command when ``command`` is ``None`` or blank."""

    @functools.wraps(original)
    def run_codex_native(*args: Any, **kwargs: Any) -> Any:
        if "command" in kwargs:
            command = kwargs["command"]
            if not isinstance(command, str) or not command.strip():
                kwargs["command"] = module._DEFAULT_CODEX_COMMAND
        return original(*args, **kwargs)

    return run_codex_native


def wrap_codex_mcp_config_overrides(
    original: Callable[..., list[str]],
) -> Callable[..., list[str]]:
    """JSON-quote the interpreter path and compact the args array (Windows paths)."""

    @functools.wraps(original)
    def codex_mcp_config_overrides(*args: Any, **kwargs: Any) -> list[str]:
        overrides = original(*args, **kwargs)
        rewritten: list[str] = []
        for item in overrides:
            if item.startswith(_COMMAND_PREFIX) and item.endswith('"'):
                item = "mcp_servers.omnigent.command=" + json.dumps(
                    item[len(_COMMAND_PREFIX) : -1]
                )
            elif item.startswith(_ARGS_PREFIX):
                item = _ARGS_PREFIX + json.dumps(
                    json.loads(item[len(_ARGS_PREFIX) :]), separators=(",", ":")
                )
            rewritten.append(item)
        return rewritten

    return codex_mcp_config_overrides


def wrap_reap_for_state_dir(module: Any, original: Callable[..., int]) -> Callable[..., int]:
    """Match and stop Windows app-servers by their private CODEX_HOME."""

    default_grace_s: float = inspect.signature(original).parameters["grace_s"].default

    @functools.wraps(original)
    def reap_codex_native_processes_for_state_dir(
        state_dir: Any, *args: Any, **kwargs: Any
    ) -> int:
        if module.os.name == "nt":
            from omnigent.harnesses.codex_native.windows_process_cleanup import (
                reap_windows_codex_processes_for_state_dir,
            )

            return reap_windows_codex_processes_for_state_dir(
                state_dir, grace_s=kwargs.get("grace_s", default_grace_s)
            )
        return original(state_dir, *args, **kwargs)

    return reap_codex_native_processes_for_state_dir
