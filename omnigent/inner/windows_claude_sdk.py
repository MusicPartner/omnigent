"""Windows adjustments for the Claude SDK executor's CLI."""

from __future__ import annotations

import asyncio
import functools
import logging
import sys
import weakref
from collections.abc import Awaitable, Callable
from types import ModuleType
from typing import Any

from omnigent.inner import claude_windows

_logger = logging.getLogger(__name__)
# Newer SDKs read the CLI on a task of their own; these are the ones whose CLI we ended.
_stopped_readers: weakref.WeakSet[asyncio.Task[Any]] = weakref.WeakSet()


class _EndedByOmnigent(logging.Filter):
    """Demote the SDK reader's report of an end that Omnigent itself caused."""

    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        if not message.startswith("Fatal error in message reader"):
            return True
        try:
            reader = asyncio.current_task()
        except RuntimeError:
            return True
        if reader not in _stopped_readers:
            return True
        _logger.debug("Claude SDK CLI ended because Omnigent stopped it: %s", message)
        return False


_ENDED_BY_OMNIGENT = _EndedByOmnigent()


def wrap_force_close_client(
    module: ModuleType, original: Callable[[Any], Awaitable[None]]
) -> Callable[[Any], Awaitable[None]]:
    """Log a CLI that Omnigent stops as an expected end on Windows.

    A CLI that had already exited is left alone: nobody asked for that end.

    :param module: ``omnigent.inner.claude_sdk_executor``.
    :param original: Upstream's ``ClaudeSDKExecutor._force_close_client``.
    """
    logging.getLogger("claude_agent_sdk._internal.query").addFilter(_ENDED_BY_OMNIGENT)

    @functools.wraps(original)
    async def force_close_client(client: Any) -> None:
        process = getattr(getattr(client, "_transport", None), "_process", None)
        read_task = getattr(getattr(client, "_query", None), "_read_task", None)
        reader = getattr(read_task, "_task", None)
        if module.IS_WINDOWS and reader is not None and process is not None:
            if process.returncode is None:
                _stopped_readers.add(reader)
        await original(client)

    return force_close_client


def prefer_native_claude(find: Callable[[], str | None]) -> Callable[[], str | None]:
    """Return ``find`` preferring a native ``claude.exe`` over npm shims on win32.

    Resolution goes through ``module`` attributes at call time so tests can patch
    ``sys`` and ``prefer_native_claude_exe`` on the executor module.
    """
    module: Any = sys.modules[find.__module__]  # type: ignore[explicit-any]  # seam rule 7
    module.prefer_native_claude_exe = claude_windows.prefer_native_claude_exe

    @functools.wraps(find)
    def wrapper() -> str | None:
        resolved = find()
        if resolved is not None and module.sys.platform == "win32":
            return module.prefer_native_claude_exe(resolved)
        return resolved

    return wrapper
