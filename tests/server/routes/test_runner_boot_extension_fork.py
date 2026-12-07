"""
A runner that is still booting after the connect grace is waited for, not replaced.

A worktree session's bootstrap can outlast the 10 s grace. The host still
reports the runner process alive, so the server waits once more instead of
launching a second runner and stopping the first one with its pending input.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from omnigent.server.routes._sessions import orchestration

pytestmark = pytest.mark.asyncio

_CLIENT = object()
_GRACE_S = 10.0
_EXTENSION_S = 20.0


async def _wait_with_statuses(
    monkeypatch: pytest.MonkeyPatch,
    *,
    statuses: list[str],
    connects_in_s: float | None,
    boot_extension_s: float,
) -> tuple[object | None, list[float]]:
    """Run the host-bound wait; the runner connects ``connects_in_s`` after the wait starts."""
    monkeypatch.setattr(orchestration, "_HOST_RUNNER_STARTUP_POLL_S", 0)
    elapsed = 0.0
    waits: list[float] = []

    async def wait(*_args, timeout_s, **_kwargs):
        nonlocal elapsed
        waits.append(timeout_s)
        if connects_in_s is not None and elapsed + timeout_s >= connects_in_s:
            elapsed = connects_in_s
            return _CLIENT
        elapsed += timeout_s
        await asyncio.sleep(0)
        return None

    remaining = list(statuses)

    async def status(*_args):
        await asyncio.sleep(0)
        return remaining.pop(0) if len(remaining) > 1 else remaining[0]

    monkeypatch.setattr(orchestration, "_wait_for_runner_client", wait)
    monkeypatch.setattr(orchestration, "_query_host_runner_status", status)
    connection = SimpleNamespace(host_id="host-1")
    result = await asyncio.wait_for(
        orchestration._wait_for_host_bound_runner_client(
            "session-1",
            None,
            None,
            runner_id="runner-1",
            timeout_s=_GRACE_S,
            runner_exit_reports=None,
            host_conn=connection,
            host_registry=SimpleNamespace(get=lambda _host_id: connection),
            boot_extension_s=boot_extension_s,
        ),
        timeout=5,
    )
    return result, waits


async def test_an_alive_runner_that_connects_in_the_extension_is_not_replaced(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    result, waits = await _wait_with_statuses(
        monkeypatch, statuses=["alive"], connects_in_s=18.0, boot_extension_s=_EXTENSION_S
    )

    assert result is _CLIENT
    assert waits == [_GRACE_S, _EXTENSION_S]


async def test_an_alive_runner_is_waited_for_only_once_more(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    result, waits = await _wait_with_statuses(
        monkeypatch, statuses=["alive"], connects_in_s=None, boot_extension_s=_EXTENSION_S
    )

    assert result is None
    assert waits == [_GRACE_S, _EXTENSION_S]


@pytest.mark.parametrize("status", ["dead", "unknown"])
async def test_a_runner_the_host_does_not_report_alive_is_replaced_at_once(
    monkeypatch: pytest.MonkeyPatch, status: str
) -> None:
    result, waits = await _wait_with_statuses(
        monkeypatch, statuses=[status], connects_in_s=None, boot_extension_s=_EXTENSION_S
    )

    assert result is None
    assert waits == [_GRACE_S]


async def test_without_an_extension_the_grace_ends_the_wait(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    result, waits = await _wait_with_statuses(
        monkeypatch, statuses=["alive"], connects_in_s=18.0, boot_extension_s=0.0
    )

    assert result is None
    assert waits == [_GRACE_S]
