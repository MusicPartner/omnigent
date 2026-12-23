"""Windows mechanics for the native Codex app-server, kept out of ``app_server``."""

from __future__ import annotations

import copy
import functools
import json
import os
import shlex
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from omnigent.inner.codex_windows import native_codex_windows_sandbox
from omnigent.inner.codex_windows_env import codex_hook_command_line
from omnigent.inner.windows_powershell import prepare_native_powershell_env
from omnigent.native import shell as native_shell

_SANDBOX_OVERRIDE_ATTR = "_windows_sandbox_override"
# Imports the hook module normally so fork patches apply (see ``hook_windows``).
WINDOWS_POLICY_HOOK_MODULE = "omnigent.harnesses.codex_native.hook_windows"
__all__ = ["apply_windows_sandbox_override", "native_codex_windows_sandbox"]


def apply_windows_sandbox_override(server: Any, windows_sandbox: str | None) -> None:
    """
    Replace the invocation-only ``windows.sandbox`` config override.

    :param server: Native app-server whose ``config_overrides`` is edited.
    :param windows_sandbox: Host sandbox mode, e.g. ``"elevated"``, or ``None``.
    """
    previous = getattr(server, _SANDBOX_OVERRIDE_ATTR, None)
    if previous is not None:
        for index in range(len(server.config_overrides) - 1, -1, -1):
            if server.config_overrides[index] == previous:
                del server.config_overrides[index]
                break
    setattr(server, _SANDBOX_OVERRIDE_ATTR, None)
    if windows_sandbox is not None:
        # Both native processes receive this invocation-only host setting.
        override = f"windows.sandbox={json.dumps(windows_sandbox)}"
        setattr(server, _SANDBOX_OVERRIDE_ATTR, override)
        server.config_overrides.append(override)


def _wrap_diagnostic_env(original: Callable[..., Any]) -> Callable[..., Any]:
    @functools.wraps(original)
    def codex_app_server_diagnostic_env(env: Any, *args: Any, **kwargs: Any) -> Any:
        prepared = prepare_native_powershell_env(env, installation_env=os.environ)
        return original(prepared, *args, **kwargs)

    return codex_app_server_diagnostic_env


def _wrap_policy_allow_cache(module: Any, original: Any) -> SimpleNamespace:
    """
    Stand in for ``app_server``'s ``policy_allow_cache`` so Windows only re-quotes the hook.

    ``_codex_policy_hook_command`` hands its ``shlex``-joined argv to
    ``guarded_hook_command``, the module's one use there. That POSIX guard answers from
    an open allow window without starting Python. It is a shortcut, not a check: without
    it every event asks the server, so Windows runs the hook directly.
    """

    def guarded_hook_command(bridge_dir: Path, command: str) -> str:
        if not native_shell.IS_WINDOWS:
            return original.guarded_hook_command(bridge_dir, command)
        python, *arguments = shlex.split(command)
        arguments = [
            WINDOWS_POLICY_HOOK_MODULE if item == module._POLICY_HOOK_MODULE else item
            for item in arguments
        ]
        # ``-I`` ignores PYTHONUTF8; ``-X utf8`` keeps non-ASCII tool input intact.
        return codex_hook_command_line([python, "-X", "utf8", *arguments])

    return SimpleNamespace(guarded_hook_command=guarded_hook_command)


def _wrap_route_turn_hook(
    original: Callable[..., dict[str, Any]],
) -> Callable[..., dict[str, Any]]:
    @functools.wraps(original)
    def _codex_route_turn_hook(
        bridge_dir: Path, python_executable: str | None, *args: Any, **kwargs: Any
    ) -> dict[str, Any]:
        hook = original(bridge_dir, python_executable, *args, **kwargs)
        if not native_shell.IS_WINDOWS:
            return hook
        command = codex_hook_command_line(shlex.split(hook["command"]))
        return {**hook, "command": command}

    return _codex_route_turn_hook


def _wrap_terminal_env(
    module: Any, original: Callable[[Any], dict[str, str]]
) -> Callable[[Any], dict[str, str]]:
    @functools.wraps(original)
    def codex_terminal_env(app_server: Any) -> dict[str, str]:
        if not module.IS_WINDOWS:
            return original(app_server)
        env = prepare_native_powershell_env(
            {**app_server.env, "CODEX_HOME": str(app_server.codex_home)},
            installation_env=os.environ,
        )
        prepared = copy.copy(app_server)
        # object.__setattr__ also covers a frozen app-server wrapper.
        object.__setattr__(prepared, "env", env)
        result = original(prepared)
        result.update({key: value for key, value in env.items() if key.casefold() == "path"})
        return result

    return codex_terminal_env
