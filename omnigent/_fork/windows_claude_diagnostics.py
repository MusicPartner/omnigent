"""Claude debug-log capture on Windows: link-safe, owner-only file operations."""

# ruff: noqa: ARG001

from __future__ import annotations

import functools
import os
from collections.abc import Callable
from typing import Any

from omnigent._fork.patches import Patch, register

_DIAGNOSTICS = "omnigent.harnesses.claude_native.diagnostics"


def _windows_or_original(name: str) -> Callable[[Callable[..., Any], Any], Any]:
    """Build a factory whose wrapper calls ``windows_diagnostics.<name>`` on Windows."""

    def factory(original: Callable[..., Any], module: Any) -> Any:
        @functools.wraps(original)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            if os.name != "nt":
                return original(*args, **kwargs)
            from omnigent.harnesses.claude_native import windows_diagnostics

            return getattr(windows_diagnostics, name)(*args, **kwargs)

        return wrapper

    factory.__qualname__ = f"_windows_or_original.{name}"
    return factory


def _augment_claude_debug_args(original: Callable[..., Any], module: Any) -> Any:
    @functools.wraps(original)
    def wrapper(args: list[str], bridge_dir: Any) -> list[str]:
        if os.name == "nt" and module.harness_stderr_capture_enabled():
            from omnigent.harnesses.claude_native import bridge, windows_diagnostics

            try:
                bridge._ensure_secure_dir(bridge_dir)
                windows_diagnostics.prepare_directory(bridge_dir)
            except Exception:  # noqa: BLE001 — diagnostics must never prevent a launch
                return args
        return original(args, bridge_dir)

    return wrapper


for _attr, _factory, _fingerprint, _reason in (
    (
        "_open_directory",
        _windows_or_original("open_directory"),
        "f8be4e8654f1b81d",
        "refuse links and junctions; require an owner-only ACL",
    ),
    (
        "_open_file",
        _windows_or_original("open_file"),
        "d84aa558237667f2",
        "open without following links; require a plain regular file",
    ),
    (
        "_stat_entry",
        _windows_or_original("stat_entry"),
        "92d1d0e2b62b3de5",
        "no dir_fd on Windows; lstat the entry",
    ),
    (
        "_unlink_entry",
        _windows_or_original("unlink_entry"),
        "c961c0141b344c6b",
        "no dir_fd on Windows; unlink the entry",
    ),
    (
        "_create_entry",
        _windows_or_original("create_file"),
        "80c3f4eac864bdcd",
        "exclusive owner-only create without following links",
    ),
    (
        "_close_directory",
        _windows_or_original("close_directory"),
        "56417d29ad94eb61",
        "a Windows directory handle is a Path with nothing to close",
    ),
    (
        "augment_claude_debug_args",
        _augment_claude_debug_args,
        "ea5584fe3e25fb52",
        "make the capture directory owner-only before opting in",
    ),
):
    register(Patch(_DIAGNOSTICS, _attr, _factory, _fingerprint, _reason))
