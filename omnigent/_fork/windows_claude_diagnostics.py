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


def _diagnostics_os(original: Any, module: Any) -> Any:
    if os.name != "nt":
        return original
    from omnigent.harnesses.claude_native import windows_diagnostics

    return windows_diagnostics.proxy_os(original)


register(
    Patch(
        _DIAGNOSTICS,
        "os",
        _diagnostics_os,
        None,  # module proxy; its call sites are pinned in tests/test_fork_patch_guards.py
        "route dir_fd calls on the Windows directory handle through link-safe helpers",
    )
)
for _attr, _factory, _fingerprint, _reason in (
    (
        "_open_directory",
        _windows_or_original("open_directory"),
        "6b7beeb1b3eacd06",
        "refuse links and junctions; require an owner-only ACL",
    ),
    (
        "_open_file",
        _windows_or_original("open_file"),
        "2fac55eb8ec275ec",
        "open without following links; require a plain regular file",
    ),
    (
        "augment_claude_debug_args",
        _augment_claude_debug_args,
        "8fc53146fc97ba55",
        "make the capture directory owner-only before opting in",
    ),
):
    register(Patch(_DIAGNOSTICS, _attr, _factory, _fingerprint, _reason))
