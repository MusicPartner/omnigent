"""Argv launch support for OS environments, which avoids shell quoting on Windows."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any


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
