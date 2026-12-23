"""Windows-only Codex CLI resolution: prefer the native binary behind npm shims."""

from __future__ import annotations

import functools
import json
import logging
import os
import shlex
import shutil
import subprocess
import time
from collections.abc import Callable, Mapping
from contextvars import ContextVar
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from omnigent._platform import IS_WINDOWS, resolve_cli_binary
from omnigent.inner.codex_windows_env import codex_hook_command_line
from omnigent.inner.windows_powershell import prepare_native_powershell_env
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


# How long a ``codex plugin list`` that timed out is not run again for its Codex home.
PLUGIN_LIST_RETRY_S = 600.0


def wrap_inventory_plugins(
    module: Any, original: Callable[[str, Path, Path | None], list[object]]
) -> Callable[[str, Path, Path | None], list[object]]:
    """Stop Windows skill menus from paying for, and logging, the same failure every time.

    Callers fall back to Codex's loaded-skill catalog as they do after any timeout.
    """
    timed_out: dict[Path, tuple[float, subprocess.TimeoutExpired]] = {}
    logged: dict[Path, set[str]] = {}
    # The messages already logged for the home being listed on this thread.
    current: ContextVar[set[str] | None] = ContextVar("codex_plugin_log", default=None)

    def first_time(record: logging.LogRecord) -> bool:
        seen, message = current.get(), record.getMessage()
        if seen is None or not message.startswith("Codex plugin "):
            return True
        if message in seen:
            return False
        seen.add(message)
        return True

    module._log.addFilter(first_time)

    @functools.wraps(original)
    def _inventory_plugins(codex_path: str, codex_home: Path, cwd: Path | None) -> list[object]:
        current.set(logged.setdefault(codex_home, set()) if IS_WINDOWS else None)
        if not IS_WINDOWS:
            return original(codex_path, codex_home, cwd)
        until, failure = timed_out.get(codex_home, (0.0, None))
        if failure is not None and time.monotonic() < until:
            raise subprocess.TimeoutExpired(failure.cmd, failure.timeout)
        try:
            return original(codex_path, codex_home, cwd)
        except subprocess.TimeoutExpired as exc:
            timed_out[codex_home] = (time.monotonic() + PLUGIN_LIST_RETRY_S, exc)
            raise

    return _inventory_plugins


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
        if not native_shell.IS_WINDOWS:
            return command
        return codex_hook_command_line(shlex.split(command))

    return _codex_router_hook_command


# Upstream symlinks auth.json into private Codex homes, falling back to a copy without symlink
# rights. Codex replaces auth.json by rename on refresh, severing hard links, so each launch
# syncs the newer login then links the pair (symlink if allowed, else hard link).
_SYNCED_CREDENTIALS = ("auth.json",)
_SOURCE_RECORD = ".omnigent-codex-source"


def _login(path: Path) -> tuple[str, datetime] | None:
    """The account and refresh time of a Codex ChatGPT login, or ``None`` for anything else."""
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
        account = document["tokens"]["account_id"]
        refreshed = datetime.fromisoformat(document["last_refresh"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if refreshed.tzinfo is None:  # Naive and aware stamps cannot be compared.
        refreshed = refreshed.replace(tzinfo=UTC)
    return (account, refreshed) if isinstance(account, str) and account else None


def _replace_atomically(source: Path, destination: Path) -> None:
    staged = destination.with_name(f".{destination.name}.omnigent-sync")
    shutil.copy2(source, staged)
    try:
        os.replace(staged, destination)
    except OSError:
        staged.unlink(missing_ok=True)
        raise


def sync_private_credentials(target_dir: Path, source_dir: Path) -> None:
    """Keep a private home's credentials and the real Codex home's in step without symlink rights.

    A private login of the same account that Codex refreshed later (``last_refresh``) is written
    back first; any other private login (older, or another account the user has since logged out
    of) is replaced, as upstream's symlink would follow the real home. Non-login files stay.
    The pair is then linked: a symlink when Windows allows one (Developer Mode is optional),
    else a hard link, which needs no privilege. When neither works, upstream copies the file.
    """
    for name in _SYNCED_CREDENTIALS:
        private, source = target_dir / name, source_dir / name
        try:
            if not source.is_file() or private.is_symlink():
                continue
            if private.is_file():
                if os.path.samefile(private, source):
                    continue
                private_login, source_login = _login(private), _login(source)
                if not private_login or not source_login:
                    continue
                if private_login[0] == source_login[0] and private_login[1] > source_login[1]:
                    _replace_atomically(private, source)
                private.unlink()
            try:
                private.symlink_to(source)
                continue
            except OSError:
                os.link(source, private)
            # Nested launches find the source home through this record, as for upstream links.
            (target_dir / _SOURCE_RECORD).write_text(f"{source_dir.resolve()}\n", encoding="utf-8")
        except OSError:
            continue  # In use, or another volume: the upstream bridge handles this file.


def wrap_populate_codex_home_config(original: Callable[..., None]) -> Callable[..., None]:
    """Share logins without symlink rights before the bridge fills the private Codex home.

    Covers ``auth.json`` and Codex's encrypted MCP login store (see codex_windows_mcp_login).
    """

    @functools.wraps(original)
    def populate(target_dir: Path, source_dir: Path, *args: Any, **kwargs: Any) -> None:
        if IS_WINDOWS and kwargs.get("include_credentials", True) and Path(source_dir).is_dir():
            Path(target_dir).mkdir(parents=True, exist_ok=True)
            sync_private_credentials(Path(target_dir), Path(source_dir))
            from omnigent.inner.codex_windows_mcp_login import share_mcp_login_store

            share_mcp_login_store(Path(target_dir), Path(source_dir))
        original(target_dir, source_dir, *args, **kwargs)

    return populate
