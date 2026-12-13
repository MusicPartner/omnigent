"""Tests for the Windows wrappers applied to the runner entry shutdown helpers."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from omnigent.inner import windows_process_shutdown
from omnigent.runner.windows_entry import (
    with_windows_parent_death_cleanup,
    with_windows_shutdown_listener,
)

calls: list[tuple[Any, ...]] = []


def _upstream_killer(
    parent_pid: int,
    request_shutdown: Any,
    *,
    adopted: Any = None,
    grace_s: float = 2.0,
    exit_fn: Any = print,
    future_option: int = 0,
) -> None:
    calls.append(("upstream", parent_pid, grace_s, future_option))
    request_shutdown()
    exit_fn(0)


@pytest.fixture(autouse=True)
def _reset_calls() -> None:
    calls.clear()


def test_parent_death_wrapper_is_transparent_off_windows() -> None:
    wrapped = with_windows_parent_death_cleanup(_upstream_killer, is_windows=lambda: False)

    wrapped(7, lambda: calls.append(("shutdown",)), exit_fn=lambda code: calls.append(("exit",)))

    assert calls == [("upstream", 7, 2.0, 0), ("shutdown",), ("exit",)]


def test_parent_death_wrapper_defaults_to_windows_grace_and_forwards_new_options(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scope = SimpleNamespace(kill=lambda: calls.append(("kill",)) or True)
    monkeypatch.setattr(
        windows_process_shutdown.psutil, "Process", lambda: SimpleNamespace(children=list)
    )
    monkeypatch.setattr(windows_process_shutdown, "snapshot_processes", lambda _children: scope)
    wrapped = with_windows_parent_death_cleanup(_upstream_killer, is_windows=lambda: True)

    wrapped(
        7,
        lambda: calls.append(("shutdown",)),
        exit_fn=lambda code: calls.append(("exit",)),
        future_option=3,
    )

    assert calls == [("upstream", 7, 30.0, 3), ("shutdown",), ("kill",), ("kill",), ("exit",)]


def test_parent_death_wrapper_keeps_explicit_grace(monkeypatch: pytest.MonkeyPatch) -> None:
    scope = SimpleNamespace(kill=lambda: True)
    monkeypatch.setattr(
        windows_process_shutdown.psutil, "Process", lambda: SimpleNamespace(children=list)
    )
    monkeypatch.setattr(windows_process_shutdown, "snapshot_processes", lambda _children: scope)
    wrapped = with_windows_parent_death_cleanup(_upstream_killer, is_windows=lambda: True)

    wrapped(7, lambda: None, grace_s=1.5, exit_fn=lambda code: None)

    assert calls == [("upstream", 7, 1.5, 0)]


async def test_signal_wrapper_forwards_everything_to_upstream_off_windows() -> None:
    seen: list[tuple[tuple[Any, ...], dict[str, Any]]] = []

    def upstream(stop_event: Any, adopted_event: Any = None, **options: Any) -> None:
        seen.append(((stop_event, adopted_event), options))

    wrapped = with_windows_shutdown_listener(upstream, is_windows=lambda: False)

    assert wrapped("stop", None, finish_work_event="finish") is None
    assert seen == [(("stop", None), {"finish_work_event": "finish"})]


class _Transport:
    def _call_connection_lost(self, exc: object) -> None:
        del exc


@pytest.mark.parametrize(
    ("windows", "exception", "callback", "forwarded"),
    [
        (True, ConnectionResetError(10054, "reset"), _Transport()._call_connection_lost, False),
        (False, ConnectionResetError(10054, "reset"), _Transport()._call_connection_lost, True),
        (True, ConnectionResetError(10054, "reset"), print, True),
        (True, RuntimeError("boom"), _Transport()._call_connection_lost, True),
    ],
)
def test_loop_exception_treats_only_the_proactor_close_reset_as_teardown(
    windows: bool, exception: BaseException, callback: Any, forwarded: bool
) -> None:
    from omnigent.runner.windows_entry import wrap_handle_loop_exception

    seen: list[dict[str, object]] = []
    debug: list[str] = []
    module = SimpleNamespace(
        IS_WINDOWS=windows,
        _logger=SimpleNamespace(debug=lambda message, **_kwargs: debug.append(message)),
    )
    handler = wrap_handle_loop_exception(lambda _loop, context: seen.append(context), module)
    context = {"exception": exception, "handle": SimpleNamespace(_callback=callback)}

    handler(None, context)  # type: ignore[arg-type]

    assert (seen == [context]) is forwarded
    assert (debug == ["asyncio teardown completed"]) is not forwarded


@pytest.mark.parametrize("windows", [True, False])
def test_entry_parent_probe_survives_a_failed_probe_only_on_windows(
    monkeypatch: pytest.MonkeyPatch, windows: bool
) -> None:
    from omnigent.runner import _entry, windows_entry

    def failing_probe(_pid: int) -> bool:
        raise MemoryError

    monkeypatch.setattr(_entry, "IS_WINDOWS", windows)
    monkeypatch.setattr(_entry, "_parent_process_is_alive", failing_probe)
    monkeypatch.setattr(_entry.os, "getppid", lambda: 4242)
    monkeypatch.setattr(windows_entry.time, "sleep", lambda _seconds: None)

    if windows:
        assert _entry._parent_is_orphaned(4242) is False
    else:
        with pytest.raises(MemoryError):
            _entry._parent_is_orphaned(4242)
