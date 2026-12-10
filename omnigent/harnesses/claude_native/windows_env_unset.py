"""Windows: carry the Claude launch's env removals in the terminal spec, not an ``env`` wrapper."""

from __future__ import annotations

import functools
from collections.abc import Callable
from typing import Any

from omnigent._platform import IS_WINDOWS


def split_env_wrapper(command: str, args: list[str]) -> tuple[list[str], str, list[str]] | None:
    """
    Split ``env -u NAME ... <program> <args>`` into its parts.

    :param command: Terminal command, e.g. ``"env"``.
    :param args: Its arguments, e.g. ``["-u", "ANTHROPIC_API_KEY", "claude", "--model", "x"]``.
    :returns: ``(names, program, program_args)``, or ``None`` when *command* is not
        an ``env`` wrapper with at least one ``-u`` pair and a program after it.
    """
    if command != "env":
        return None
    names: list[str] = []
    index = 0
    while index + 1 < len(args) and args[index] == "-u":
        names.append(args[index + 1])
        index += 2
    if not names or index >= len(args):
        return None
    return names, args[index], args[index + 1 :]


def wrap_terminal_request(original: Callable[..., Any]) -> Callable[..., Any]:
    """On Windows, start the real Claude executable and pass the removals as ``env_unset``."""

    @functools.wraps(original)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        body = original(*args, **kwargs)
        if not IS_WINDOWS:
            return body
        spec = body["spec"]
        parts = split_env_wrapper(spec["command"], spec["args"])
        if parts is None:
            return body
        names, program, program_args = parts
        if "claude_settings_args_start" in body:
            # The boundary indexes the args; the removed wrapper prefix shifted them.
            body["claude_settings_args_start"] -= len(spec["args"]) - len(program_args)
        spec["command"] = program
        spec["args"] = program_args
        spec["env_unset"] = names
        return body

    return wrapper
