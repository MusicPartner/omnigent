"""Windows mechanics for the native Codex app-server, kept out of ``app_server``."""

from __future__ import annotations

import copy
import functools
import json
import os
import shlex
from collections.abc import Callable
from pathlib import Path
from typing import Any

from omnigent._platform import IS_WINDOWS
from omnigent.inner.codex_windows import native_codex_windows_sandbox
from omnigent.inner.codex_windows_env import (
    prepare_native_powershell_env,
    shell_join,
    windows_hook_command,
)
from omnigent.native import shell as native_shell

_SANDBOX_OVERRIDE_ATTR = "_windows_sandbox_override"
__all__ = ["apply_windows_sandbox_override", "install", "native_codex_windows_sandbox"]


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


def _wrap_policy_hook_command(module: Any, original: Callable[..., str]) -> Callable[..., str]:
    @functools.wraps(original)
    def _codex_policy_hook_command(
        bridge_dir: Path, python_executable: str | None, *args: Any, **kwargs: Any
    ) -> str:
        windows_command = windows_hook_command(
            python_executable or module.sys.executable,
            module._POLICY_HOOK_MODULE,
            "evaluate-policy",
            bridge_dir,
        )
        if windows_command is not None:
            return windows_command
        return original(bridge_dir, python_executable, *args, **kwargs)

    return _codex_policy_hook_command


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
        command = shell_join(shlex.split(hook["command"]))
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


def install(module: Any) -> None:
    """
    Rebind the app-server's Windows-sensitive helpers on ``module``.

    :param module: The ``app_server`` module, patched in place at import end.
    """
    module.IS_WINDOWS = IS_WINDOWS
    module.codex_app_server_diagnostic_env = _wrap_diagnostic_env(
        module.codex_app_server_diagnostic_env
    )
    module._codex_policy_hook_command = _wrap_policy_hook_command(
        module, module._codex_policy_hook_command
    )
    module._codex_route_turn_hook = _wrap_route_turn_hook(module._codex_route_turn_hook)
    module.codex_terminal_env = _wrap_terminal_env(module, module.codex_terminal_env)
