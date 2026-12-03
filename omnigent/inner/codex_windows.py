"""Windows-only Codex CLI resolution: prefer the native binary behind npm shims."""

from __future__ import annotations

import functools
import os
import shlex
from collections.abc import Callable, Mapping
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


def wrap_find_codex_cli(
    module: Any, original: Callable[[], str | None]
) -> Callable[[], str | None]:
    """Return ``original`` preferring the native codex binary over npm shims on Windows."""

    @functools.wraps(original)
    def _find_codex_cli() -> str | None:
        resolved = original()
        if not module.IS_WINDOWS or resolved is None:
            return resolved
        return prefer_native_codex_exe(resolved)

    return _find_codex_cli


def wrap_clean_codex_env(original: Callable[..., dict[str, str]]) -> Callable[..., dict[str, str]]:
    """Return ``original`` preferring a native PowerShell on PATH."""

    @functools.wraps(original)
    def _clean_codex_env(*args: Any, **kwargs: Any) -> dict[str, str]:
        env = original(*args, **kwargs)
        return prepare_native_powershell_env(env, installation_env=os.environ)

    return _clean_codex_env


def wrap_router_hook_command(original: Callable[..., str]) -> Callable[..., str]:
    """Return ``original`` with the hook command re-quoted for Windows."""

    @functools.wraps(original)
    def _codex_router_hook_command(*args: Any, **kwargs: Any) -> str:
        # The POSIX join round-trips exactly, so re-quote the same argv for Windows.
        command = original(*args, **kwargs)
        return shell_join(shlex.split(command)) if native_shell.IS_WINDOWS else command

    return _codex_router_hook_command


# Credential files a private Codex home links to the real home. Windows without symlink
# rights falls back to a copy, which the bridge then never refreshes.
_REFRESHABLE_CREDENTIAL_COPIES = ("auth.json", ".credentials.json")


def drop_stale_credential_copies(target_dir: Path, source_dir: Path) -> None:
    """Remove copied credentials older than the real home's, so the bridge links them again.

    A copy newer than its source is kept: Codex may have refreshed tokens into it.
    """
    for name in _REFRESHABLE_CREDENTIAL_COPIES:
        copy, source = target_dir / name, source_dir / name
        try:
            if copy.is_symlink() or not copy.is_file() or not source.is_file():
                continue
            if os.path.samefile(copy, source):
                continue
            if copy.stat().st_mtime < source.stat().st_mtime:
                copy.unlink()
        except OSError:
            continue  # In use or unreadable: the bridge keeps the existing copy.


def wrap_populate_codex_home_config(original: Callable[..., None]) -> Callable[..., None]:
    """Refresh stale credential copies before the bridge links the private Codex home."""

    @functools.wraps(original)
    def populate(target_dir: Path, source_dir: Path, *args: Any, **kwargs: Any) -> None:
        if IS_WINDOWS and kwargs.get("include_credentials", True):
            drop_stale_credential_copies(Path(target_dir), Path(source_dir))
        original(target_dir, source_dir, *args, **kwargs)

    return populate
