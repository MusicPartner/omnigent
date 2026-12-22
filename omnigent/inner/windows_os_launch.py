"""Argv launch support for OS environments, which avoids shell quoting on Windows."""

from __future__ import annotations

import functools
from collections.abc import Callable, Sequence
from typing import Any

_SHELL_FAILURE = "Failed to run shell command: "


class LaunchCommand(str):
    """A shell operation's command that runs its *argv* as is, without the shell."""

    argv: list[str]

    def __new__(cls, argv: list[str]) -> LaunchCommand:
        instance = super().__new__(cls, "launch")
        instance.argv = argv
        return instance


def wrap_helper_request(original: Callable[..., Any]) -> Callable[..., Any]:
    """Add the ``launch`` operation: ``shell`` with its limits, but an argv and no shell."""

    @functools.wraps(original)
    def _handle_helper_request(*, request: dict[str, Any], **context: Any) -> Any:
        if request.get("op") != "launch":
            return original(request=request, **context)
        argv = request.get("argv")
        if (
            not isinstance(argv, list)
            or not argv
            or not all(isinstance(arg, str) for arg in argv)
            or not argv[0]
        ):
            return {"error": "argv must contain an executable and string arguments"}
        shell_request = {**request, "op": "shell", "command": LaunchCommand(argv)}
        result = original(request=shell_request, **context)
        error = result.get("error")
        if isinstance(error, str) and error.startswith(_SHELL_FAILURE):
            result["error"] = "Failed to run command: " + error.removeprefix(_SHELL_FAILURE)
        if "shell" in result:
            result["shell"] = None
        return result

    return _handle_helper_request


async def unsupported_launch_command(
    self: Any,
    argv: Sequence[str],
    timeout: int | None = None,
    max_output: int | None = None,
) -> dict[str, Any]:  # type: ignore[explicit-any]
    """Run an argv command inside this environment without a shell.

    :param argv: Executable and arguments, without shell quoting.
    :param timeout: Maximum execution time in seconds.
    :param max_output: Maximum characters per output field.
    :returns: The command result.
    """
    raise NotImplementedError


def caller_process_launch_command(module: Any) -> Any:
    """Build ``CallerProcessOSEnvironment.launch_command`` bound to *module*'s helpers."""

    async def launch_command(
        self: Any,
        argv: Sequence[str],
        timeout: int | None = None,
        max_output: int | None = None,
    ) -> dict[str, Any]:  # type: ignore[explicit-any]
        """Run argv through the sandboxed helper, preserving its child environment.

        :param argv: Executable and arguments, without shell quoting.
        :param timeout: Maximum execution time in seconds.
        :param max_output: Maximum characters per output field.
        :returns: The command result.
        """
        request: dict[str, object] = {
            "op": "launch",
            "argv": list(argv),
            "timeout": 120 if timeout is None else timeout,
        }
        if max_output is not None:
            request["max_output"] = max_output
        result: dict[str, Any] = await module.run_sync_on_thread(  # type: ignore[explicit-any]
            self._helper.request, request
        )
        return result

    return launch_command
