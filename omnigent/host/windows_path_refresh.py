"""Refresh a runner's PATH from the Windows registry (fork feature).

A long-running host keeps the PATH it started with, so a CLI installed later (winget,
``omni prerequisites --fix``) is invisible to runners until a host restart. Each runner
launch merges the current User and Machine PATH into the runner environment.
"""

from __future__ import annotations

import functools
import importlib
import logging
import os
from collections.abc import Callable
from typing import Any

from omnigent._platform import IS_WINDOWS

logger = logging.getLogger(__name__)

_USER_ENVIRONMENT_KEY = "Environment"
_MACHINE_ENVIRONMENT_KEY = r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"


def _entry_identity(entry: str) -> str:
    return entry.strip().strip('"').rstrip("\\/").lower()


def merged_windows_path(process_path: str, user_path: str, machine_path: str) -> str:
    """Return process entries first, then new user, then new machine entries.

    Entries are deduplicated case-insensitively, ignoring surrounding quotes and
    trailing separators; empty entries are dropped and the first spelling wins.
    """
    seen: set[str] = set()
    merged: list[str] = []
    for source in (process_path, user_path, machine_path):
        for entry in source.split(os.pathsep):
            identity = _entry_identity(entry)
            if not identity or identity in seen:
                continue
            seen.add(identity)
            merged.append(entry.strip())
    return os.pathsep.join(merged)


def _read_registry_path(hive_name: str, subkey: str) -> str:
    # Type checks run for Linux, where winreg has no attributes; load it by name.
    winreg: Any = importlib.import_module("winreg")
    hive = getattr(winreg, hive_name)
    try:
        with winreg.OpenKey(hive, subkey) as key:
            value, kind = winreg.QueryValueEx(key, "Path")
    except FileNotFoundError:
        return ""
    if not isinstance(value, str):
        return ""
    return winreg.ExpandEnvironmentStrings(value) if kind == winreg.REG_EXPAND_SZ else value


def read_registry_paths() -> tuple[str, str]:
    """Return the current ``(user_path, machine_path)`` with variables expanded."""
    return (
        _read_registry_path("HKEY_CURRENT_USER", _USER_ENVIRONMENT_KEY),
        _read_registry_path("HKEY_LOCAL_MACHINE", _MACHINE_ENVIRONMENT_KEY),
    )


def refresh_path_in_env(env: dict[str, str]) -> dict[str, str]:
    """Merge the registry PATH into *env*'s single PATH key; unchanged on any failure."""
    path_keys = [key for key in env if key.upper() == "PATH"]
    if not path_keys:
        return env
    try:
        user_path, machine_path = read_registry_paths()
    except Exception:
        logger.debug("registry PATH refresh failed; keeping inherited PATH", exc_info=True)
        return env
    merged = merged_windows_path(env[path_keys[0]], user_path, machine_path)
    for key in path_keys:
        del env[key]
    env[path_keys[0]] = merged
    return env


def wrap_build_runner_env(original: Callable[..., Any]) -> Callable[..., Any]:
    """Refresh PATH in the runner environment on Windows; a no-op elsewhere."""

    @functools.wraps(original)
    def _build_runner_env(*args: Any, **kwargs: Any) -> Any:
        env = original(*args, **kwargs)
        if not IS_WINDOWS:
            return env
        return refresh_path_in_env(env)

    return _build_runner_env
