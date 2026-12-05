"""Windows-runnable auth commands for Codex provider overrides and Databricks tokens.

Upstream builds POSIX shell text (``printf``, ``sh -c``, ``jq``) that Codex cannot
run on Windows. These wrappers keep the upstream text on POSIX and, on Windows,
emit a Python-based argv Codex starts directly.
"""

from __future__ import annotations

import ctypes
import functools
import json
import os
import re
import shlex
import subprocess
import sys
from collections.abc import Callable
from typing import Any

from omnigent import _platform

_TOKEN_MODULE = "omnigent.inner.windows_databricks_token"
_PRINTF_PREFIX = "printf %s "
_PRINTF_ENV_VAR = re.compile(r'printf %s "\$([A-Za-z_][A-Za-z0-9_]*)"')


def databricks_token_argv(host: str, profile: str | None) -> list[str]:
    """Argv that prints a Databricks bearer token on stdout."""
    argv = [sys.executable, "-m", _TOKEN_MODULE, "--host", host.rstrip("/")]
    if profile:
        argv += ["--profile", profile]
    return argv


def _split_windows_command_line(text: str) -> list[str]:
    """Split with the Windows rules, the inverse of :func:`subprocess.list2cmdline`."""
    shell32 = ctypes.windll.shell32  # type: ignore[attr-defined]
    shell32.CommandLineToArgvW.restype = ctypes.POINTER(ctypes.c_wchar_p)
    count = ctypes.c_int(0)
    parts = shell32.CommandLineToArgvW(text, ctypes.byref(count))
    try:
        return [parts[index] for index in range(count.value)]
    finally:
        ctypes.windll.kernel32.LocalFree(parts)  # type: ignore[attr-defined]


def auth_command_argv(auth_command: str) -> list[str]:
    """Return the argv that runs an upstream auth command on Windows.

    A ``printf %s <key>`` static-key command (or ``"$VAR"`` reference) becomes a
    Python one-liner, the
    Databricks token command keeps its argv, and anything else runs under ``cmd``.
    """
    env_var = _PRINTF_ENV_VAR.fullmatch(auth_command)
    if env_var is not None:
        reader = f"import os, sys; sys.stdout.write(os.environ.get({env_var.group(1)!r}, ''))"
        return [sys.executable, "-I", "-c", reader]
    if auth_command.startswith(_PRINTF_PREFIX):
        try:
            tokens = shlex.split(auth_command)
        except ValueError:
            tokens = []
        if len(tokens) == 3:
            return [sys.executable, "-I", "-c", f"import sys; sys.stdout.write({tokens[2]!r})"]
    if _TOKEN_MODULE in auth_command:
        argv = _split_windows_command_line(auth_command)
        if argv[1:3] == ["-m", _TOKEN_MODULE]:
            return argv
    return [os.environ.get("COMSPEC") or "cmd.exe", "/c", auth_command]


def wrap_databricks_bearer_token_command(
    original: Callable[..., str],
) -> Callable[..., str]:
    """Return the Python token command on Windows, where ``sh`` and ``jq`` are absent."""

    @functools.wraps(original)
    def databricks_bearer_token_command(
        host: str, profile: str | None = None, fallback_command: str | None = None
    ) -> str:
        if not _platform.IS_WINDOWS:
            return original(host, profile, fallback_command)
        return subprocess.list2cmdline(databricks_token_argv(host, profile))

    return databricks_bearer_token_command


def wrap_databricks_codex_config_overrides(
    original: Callable[..., list[str]],
) -> Callable[..., list[str]]:
    """Run the legacy auth command directly instead of through ``sh -c``."""

    @functools.wraps(original)
    def databricks_codex_config_overrides(**kwargs: Any) -> list[str]:
        if _platform.IS_WINDOWS:
            auth_config = kwargs.get("auth_config")
            configured = auth_config.get("command") if auth_config is not None else None
            if not (isinstance(configured, str) and configured.strip()):
                command, *args = auth_command_argv(kwargs["auth_command"])
                merged: dict[str, object] = dict(auth_config or {})
                merged.update(command=command, args=args)
                kwargs["auth_config"] = merged
        return original(**kwargs)

    return databricks_codex_config_overrides


def wrap_provider_codex_config_overrides(
    original: Callable[..., list[str]],
) -> Callable[..., list[str]]:
    """Replace the ``sh -c`` auth command in the provider override with a Windows one."""

    @functools.wraps(original)
    def provider_codex_config_overrides(**kwargs: Any) -> list[str]:
        overrides = original(**kwargs)
        if not _platform.IS_WINDOWS:
            return overrides
        auth_command = kwargs["auth_command"]
        posix_auth = f'command="sh",args=["-c",{json.dumps(auth_command)}]'
        command, *args = auth_command_argv(auth_command)
        windows_auth = f"command={json.dumps(command)},args={json.dumps(args)}"
        return [override.replace(posix_auth, windows_auth) for override in overrides]

    return provider_codex_config_overrides
