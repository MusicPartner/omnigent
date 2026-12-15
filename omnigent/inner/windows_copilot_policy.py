"""Copilot permission requests on Windows: PowerShell shell calls and backslash paths.

The Copilot CLI runs shell commands with PowerShell on Windows, so its shell
request is named ``PowerShell`` for the Windows shell analysis. It also names
write targets with backslashes, which the upstream path normalisation refuses.
"""

from __future__ import annotations

import functools
from collections.abc import Callable
from typing import Any

from omnigent import _platform

_COPILOT_SHELL_KIND = "shell"
_WINDOWS_SHELL_TOOL = "PowerShell"

_PolicyInput = tuple[str, dict[str, Any]]  # type: ignore[explicit-any]


def shell_policy_input(name: str, arguments: dict[str, Any]) -> _PolicyInput:  # type: ignore[explicit-any]
    """
    Name a Copilot shell request ``PowerShell`` on Windows.

    :param name: Policy tool name, e.g. ``"shell"``.
    :param arguments: Policy arguments, e.g. ``{"kind": "shell", "command": "ls"}``.
    :returns: ``(name, arguments)``, unchanged for other requests.
    """
    if not _platform.IS_WINDOWS or name != _COPILOT_SHELL_KIND:
        return name, arguments
    return _WINDOWS_SHELL_TOOL, arguments


def wrap_permission_policy_input(
    original: Callable[..., _PolicyInput],
) -> Callable[..., _PolicyInput]:
    """Wrap ``_permission_policy_input`` with :func:`shell_policy_input`."""

    @functools.wraps(original)
    def _permission_policy_input(request: Any, **kwargs: Any) -> _PolicyInput:  # type: ignore[explicit-any]
        return shell_policy_input(*original(request, **kwargs))

    return _permission_policy_input


def wrap_normalize_write_path(
    original: Callable[..., str], invalid: type[Exception]
) -> Callable[..., str]:
    """On Windows, read a backslash in a Copilot write path as the separator it is.

    A UNC or device path (``\\\\host\\share``, ``//?/...``) is refused with *invalid*
    before resolving it would contact the named host.
    """

    @functools.wraps(original)
    def _normalize_copilot_write_path(path: str, **kwargs: Any) -> str:  # type: ignore[explicit-any]
        if _platform.IS_WINDOWS:
            path = path.replace("\\", "/")
            if path.startswith("//"):
                raise invalid("Copilot write path is invalid.")
        return original(path, **kwargs)

    return _normalize_copilot_write_path
