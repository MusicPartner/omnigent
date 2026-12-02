"""Windows-only Codex CLI resolution: prefer the native binary behind npm shims."""

from __future__ import annotations

import functools
import os
import shlex
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from omnigent._platform import IS_WINDOWS, resolve_cli_binary
from omnigent.inner.codex_windows_env import prepare_native_powershell_env, shell_join
from omnigent.native import shell as native_shell


def prefer_native_codex_exe(resolved: str) -> str:
    """Resolve an npm ``.cmd``/``.bat`` codex shim to the native binary, if found.

    :param resolved: Path returned by :func:`resolve_cli_binary` for ``"codex"``.
    :returns: A native ``codex.exe`` path when one can be found, else ``resolved``.
    """
    path = Path(resolved)
    if path.suffix.lower() not in {".cmd", ".bat"}:
        return resolved

    # Passing TOML/JSON-valued ``-c`` arguments through an npm batch shim lets
    # cmd.exe split their embedded spaces. The npm package ships the real Rust
    # binary below the shim; invoke it directly so argv reaches Codex unchanged.
    package_root = path.parent / "node_modules" / "@openai" / "codex"
    try:
        native_candidates = sorted(package_root.glob("**/vendor/**/codex.exe"))
    except OSError:
        native_candidates = []
    for candidate in native_candidates:
        if candidate.is_file():
            return str(candidate)

    native_on_path = resolve_cli_binary("codex.exe")
    return native_on_path or resolved


CODEX_WINDOWS_SANDBOX_ENV_VAR = "OMNIGENT_CODEX_WINDOWS_SANDBOX"


def native_codex_windows_sandbox(env: Mapping[str, str] | None = None) -> str | None:
    """Resolve the host's explicit sandbox override for native Omnigent sessions."""
    if not IS_WINDOWS:
        return None
    value = (os.environ if env is None else env).get(CODEX_WINDOWS_SANDBOX_ENV_VAR)
    if value is None:
        return None
    if value not in {"elevated", "unelevated"}:
        raise ValueError(f"{CODEX_WINDOWS_SANDBOX_ENV_VAR} must be 'elevated' or 'unelevated'")
    return value


def install_executor(module: Any) -> None:
    """
    Rebind the Codex executor's Windows-sensitive helpers on ``module``.

    :param module: The ``codex_executor`` module, patched in place at import end.
    """
    module.IS_WINDOWS = IS_WINDOWS
    original_find = module._find_codex_cli
    original_env = module._clean_codex_env
    original_router = module._codex_router_hook_command

    @functools.wraps(original_find)
    def _find_codex_cli() -> str | None:
        resolved = original_find()
        if not module.IS_WINDOWS or resolved is None:
            return resolved
        return prefer_native_codex_exe(resolved)

    @functools.wraps(original_env)
    def _clean_codex_env(*args: Any, **kwargs: Any) -> dict[str, str]:
        env = original_env(*args, **kwargs)
        return prepare_native_powershell_env(env, installation_env=os.environ)

    @functools.wraps(original_router)
    def _codex_router_hook_command(*args: Any, **kwargs: Any) -> str:
        # The POSIX join round-trips exactly, so re-quote the same argv for Windows.
        command = original_router(*args, **kwargs)
        return shell_join(shlex.split(command)) if native_shell.IS_WINDOWS else command

    module._find_codex_cli = _find_codex_cli
    module._codex_router_hook_command = _codex_router_hook_command
    module._clean_codex_env = _clean_codex_env
