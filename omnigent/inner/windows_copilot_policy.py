"""Give policies the command text of a Copilot shell permission request on Windows.

Copilot's shell request carries the command as ``fullCommandText``, while the
shell policies read ``command``, so they saw no command at all. On Windows the
Copilot CLI runs shell commands with PowerShell, so the call is named
``PowerShell`` for the Windows shell analysis.
"""

from __future__ import annotations

import functools
from collections.abc import Callable
from typing import Any

from omnigent import _platform

_COPILOT_SHELL_KIND = "shell"
_COMMAND_TEXT_KEY = "fullCommandText"
_WINDOWS_SHELL_TOOL = "PowerShell"

_PolicyInput = tuple[str, dict[str, Any]]  # type: ignore[explicit-any]


def shell_policy_input(name: str, arguments: dict[str, Any]) -> _PolicyInput:  # type: ignore[explicit-any]
    """
    Name a Copilot shell request ``PowerShell`` on Windows and add its ``command``.

    :param name: Policy tool name, e.g. ``"shell"``.
    :param arguments: The request's wire form, e.g. ``{"kind": "shell", "fullCommandText": "ls"}``.
    :returns: ``(name, arguments)``, unchanged for other requests.
    """
    command = arguments.get(_COMMAND_TEXT_KEY)
    if not _platform.IS_WINDOWS or name != _COPILOT_SHELL_KIND or not isinstance(command, str):
        return name, arguments
    return _WINDOWS_SHELL_TOOL, {**arguments, "command": command}


def wrap_permission_policy_input(
    original: Callable[[Any], _PolicyInput],  # type: ignore[explicit-any]
) -> Callable[[Any], _PolicyInput]:  # type: ignore[explicit-any]
    """Wrap ``_permission_policy_input`` with :func:`shell_policy_input`."""

    @functools.wraps(original)
    def _permission_policy_input(request: Any) -> _PolicyInput:  # type: ignore[explicit-any]
        return shell_policy_input(*original(request))

    return _permission_policy_input
