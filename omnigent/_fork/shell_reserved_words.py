"""Show the policies the command behind ``do``, ``then``, ``!`` or ``winpty``."""

from __future__ import annotations

import functools
from collections.abc import Callable
from types import ModuleType
from typing import Any

from omnigent._fork.patches import Patch, register

_SHELL = "omnigent.policies.builtins._shell"


def _split(
    original: Callable[[str], list[str]], _module: ModuleType
) -> Callable[[str], list[str]]:
    from omnigent.policies.windows_shell_variables import with_reserved_word_commands

    @functools.wraps(original)
    def split_command_segments(command: str) -> list[str]:
        return with_reserved_word_commands(original(command))

    return split_command_segments


def _completed(original: Callable[..., None], _module: ModuleType) -> Callable[..., None]:
    from omnigent.policies.windows_shell_variables import with_reserved_word_commands

    @functools.wraps(original)
    def init(self: Any, reason: str, completed_segments: list[str]) -> None:
        original(self, reason, completed_segments)
        self.completed_segments = with_reserved_word_commands(self.completed_segments)

    return init


def _with_winpty(
    original: dict[str, frozenset[str]], _module: ModuleType
) -> dict[str, frozenset[str]]:
    return original | {"winpty": frozenset()}


register(
    Patch(
        _SHELL,
        "split_command_segments",
        _split,
        "f566f2e85c11dd6c",
        "also judge the command behind a reserved word",
    )
)
register(
    Patch(
        _SHELL,
        "UnsupportedShellSyntax.__init__",
        _completed,
        "e4a46b893791ab0b",
        "also judge the command behind a reserved word in a command that is read in part",
    )
)
register(Patch(_SHELL, "_FLAG_WRAPPERS", _with_winpty, None, "judge the command winpty runs"))
