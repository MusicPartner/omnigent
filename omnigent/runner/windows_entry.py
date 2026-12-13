"""Windows layer over the runner entry shutdown helpers.

``omnigent.runner._entry`` keeps the upstream definitions; the fork patch registry
(``omnigent/_fork/windows_runner.py``) wraps them with these, so POSIX behavior is the
upstream function unchanged and Windows adds the child-process census, a parent probe that survives
transient errors and the shutdown listener.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import inspect
import logging
import signal
import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from omnigent.inner.windows_process_shutdown import ShutdownListener

_logger = logging.getLogger(__name__)

_WINDOWS_PARENT_DEATH_GRACE_S = 30.0
_PROBE_BACKOFF_START_S = 0.5
_PROBE_BACKOFF_MAX_S = 5.0


def _snapshot_children(failure: str) -> Any:
    """Snapshot the runner's current child processes, or ``None`` when unavailable.

    :param failure: Log message used when psutil cannot enumerate the children.
    :returns: A process scope exposing ``kill()``, or ``None``.
    """
    import psutil

    from omnigent.inner.windows_process_shutdown import snapshot_processes

    try:
        return snapshot_processes(psutil.Process().children())
    except psutil.Error:
        _logger.exception(failure)
        return None


def with_windows_parent_death_cleanup(
    upstream: Callable[..., None], *, is_windows: Callable[[], bool]
) -> Callable[..., None]:
    """Wrap ``_run_parent_death_killer`` with the Windows grace and child census.

    On Windows the default grace is 30 s, the runner's children are snapshotted before
    the graceful request, and those plus any children started during the grace window
    are killed before the hard exit. Elsewhere *upstream* runs unchanged.

    :param upstream: The upstream ``_run_parent_death_killer``.
    :param is_windows: Reports whether the Windows behavior applies at call time.
    :returns: A function with *upstream*'s signature.
    """
    signature = inspect.signature(upstream)

    @functools.wraps(upstream)
    def killer(*args: Any, **kwargs: Any) -> None:
        if not is_windows():
            return upstream(*args, **kwargs)
        bound = signature.bind(*args, **kwargs)
        if bound.arguments.get("grace_s") is None:
            bound.arguments["grace_s"] = _WINDOWS_PARENT_DEATH_GRACE_S
        request_shutdown = bound.arguments["request_shutdown"]
        exit_fn: Callable[[int], None] = (
            bound.arguments["exit_fn"]
            if "exit_fn" in bound.arguments
            else signature.parameters["exit_fn"].default
        )
        owned_children: Any = None

        def request_with_census() -> None:
            nonlocal owned_children
            owned_children = _snapshot_children(
                "Could not snapshot runner children before parent-death shutdown"
            )
            request_shutdown()

        def exit_after_child_cleanup(code: int) -> None:
            late_children = _snapshot_children(
                "Could not snapshot late runner children during parent-death shutdown"
            )
            if late_children is not None and not late_children.kill():
                _logger.error("Late runner children survived parent-death shutdown fallback")
            if owned_children is not None and not owned_children.kill():
                _logger.error("Runner children survived parent-death shutdown fallback")
            exit_fn(code)

        bound.arguments["request_shutdown"] = request_with_census
        bound.arguments["exit_fn"] = exit_after_child_cleanup
        return upstream(*bound.args, **bound.kwargs)

    return killer


def with_resilient_parent_probe(
    upstream: Callable[[int], bool], *, is_windows: Callable[[], bool]
) -> Callable[[int], bool]:
    """Keep the parent-death watcher alive when its liveness probe fails.

    The watcher thread polls ``_parent_is_orphaned``; an exception there (psutil raised
    ``MemoryError`` on a host near memory exhaustion) ended the thread silently and left
    the runner without a parent-death watch. On Windows a failed probe counts as "parent
    alive" and the next poll retries after a growing pause (0.5 s doubling to 5 s), so a
    starved host is not hammered. The first failure and the recovery are each logged
    once. Elsewhere *upstream* runs unchanged.

    :param upstream: The upstream ``_parent_is_orphaned``.
    :param is_windows: Reports whether the Windows behavior applies at call time.
    :returns: A probe with *upstream*'s signature.
    """
    failures = 0

    @functools.wraps(upstream)
    def probe(parent_pid: int) -> bool:
        nonlocal failures
        if not is_windows():
            return upstream(parent_pid)
        try:
            orphaned = upstream(parent_pid)
        except Exception:
            if failures == 0:
                # Logging itself can fail under the memory pressure that caused this.
                with contextlib.suppress(Exception):
                    _logger.warning("Parent liveness probe failed; retrying", exc_info=True)
            time.sleep(min(_PROBE_BACKOFF_START_S * 2**failures, _PROBE_BACKOFF_MAX_S))
            failures = min(failures + 1, 8)
            return False
        if failures:
            failures = 0
            with contextlib.suppress(Exception):
                _logger.info("Parent liveness probe recovered")
        return orphaned

    return probe


def with_windows_shutdown_listener(
    upstream: Callable[..., None], *, is_windows: Callable[[], bool]
) -> Callable[..., ShutdownListener | None]:
    """Wrap ``_install_signal_handlers`` with the Windows host shutdown listener.

    On Windows, console signals and the host's shutdown event request the same graceful
    shutdown, and the listener is returned (it also closes when the calling task ends).
    Elsewhere *upstream* runs unchanged and ``None`` is returned.

    :param upstream: The upstream ``_install_signal_handlers``.
    :param is_windows: Reports whether the Windows behavior applies at call time.
    :returns: A function with *upstream*'s signature returning the Windows listener.
    """
    signature = inspect.signature(upstream)

    @functools.wraps(upstream)
    def install(*args: Any, **kwargs: Any) -> ShutdownListener | None:
        if not is_windows():
            upstream(*args, **kwargs)
            return None
        from omnigent.inner.windows_process_shutdown import install_shutdown_listener

        arguments = signature.bind(*args, **kwargs).arguments
        stop_event: asyncio.Event = arguments["stop_event"]
        record_reason: Callable[[str], None] | None = arguments.get("record_reason")
        mark_shutting_down: Callable[[], None] | None = arguments.get("mark_shutting_down")
        loop = asyncio.get_running_loop()

        def request_shutdown(reason: str) -> None:
            if record_reason is not None:
                record_reason(reason)
            if mark_shutting_down is not None:
                mark_shutting_down()
            stop_event.set()

        def notify_shutdown() -> None:
            loop.call_soon_threadsafe(request_shutdown, "host requested shutdown")

        listener = install_shutdown_listener(notify_shutdown)
        owner_task = asyncio.current_task()
        if owner_task is not None:
            owner_task.add_done_callback(lambda _task: listener.close())
        for sig in (signal.SIGINT, signal.SIGTERM, getattr(signal, "SIGBREAK", None)):
            if sig is not None:
                signal.signal(
                    sig,
                    lambda signum, _frame: loop.call_soon_threadsafe(
                        request_shutdown, f"received {signal.Signals(signum).name}"
                    ),
                )
        return listener

    return install


def _proactor_close_reset(context: dict[str, object]) -> bool:
    """Whether *context* is the proactor's reset-on-close of an already gone peer."""
    exc = context.get("exception")
    handle = context.get("handle")
    callback = getattr(handle, "_callback", None)
    while isinstance(callback, functools.partial):
        callback = callback.func
    name = getattr(callback, "__qualname__", "") or ""
    return isinstance(exc, ConnectionResetError) and name.endswith("._call_connection_lost")


def wrap_handle_loop_exception(original: Callable[..., None], module: Any) -> Callable[..., None]:
    """Log the Windows proactor's close-time ``ConnectionResetError`` as teardown.

    When a child process or socket peer has already gone, the proactor's
    ``shutdown()`` in ``_call_connection_lost`` raises WinError 10054. The
    transport is closed either way; upstream logs it as a failed callback.
    """

    @functools.wraps(original)
    def wrapper(loop: asyncio.AbstractEventLoop, context: dict[str, object]) -> None:
        if module.IS_WINDOWS and _proactor_close_reset(context):
            module._logger.debug("asyncio teardown completed", exc_info=context.get("exception"))
            return
        original(loop, context)

    return wrapper
