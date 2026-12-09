"""Fork-owned tests for copilot_executor, kept out of the upstream test file."""

from __future__ import annotations

import logging

import pytest

from omnigent.inner.copilot_executor import CopilotExecutor
from tests.inner.test_copilot_executor import _install_fake_copilot, _user


async def test_close_reaps_only_owned_copilot_sessions_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = _install_fake_copilot(monkeypatch, [[], []])
    ex = CopilotExecutor(github_token="fixture-token")
    for session_id in ("first", "neighbor"):
        _ = [event async for event in ex.run_turn([_user("hi", session_id)], [], "")]
    await ex.close_session("first")
    assert state["session_closed"] == 1
    assert state["client_closed"] == 1
    assert set(ex._session_states) == {"neighbor"}
    await ex.close_session("first")
    await ex.close()
    await ex.close()
    assert state["session_closed"] == 2
    assert state["client_closed"] == 2
    assert ex._session_states == {}


async def _run_aborted_turn(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, before_abort: str | None
) -> list[logging.LogRecord]:
    """Run a turn whose send fails with the SDK's abort error; return the failure logs."""
    _install_fake_copilot(monkeypatch, [[]])
    ex = CopilotExecutor(github_token="fixture-token")
    original = ex._ensure_session

    async def ensure(state, *args, **kwargs):
        await original(state, *args, **kwargs)

        async def send_and_wait(*_a: object, **_k: object) -> None:
            if before_abort == "interrupt":
                await ex.interrupt_session("conv1")
            elif before_abort == "close":
                state_key = next(iter(ex._session_states))
                await ex.close_session(state_key)
            elif before_abort == "refuse":
                ex._approval_refused = True
            raise RuntimeError("Session aborted before response completed")

        state.session.send_and_wait = send_and_wait

    monkeypatch.setattr(ex, "_ensure_session", ensure)
    with caplog.at_level(logging.INFO, logger="omnigent.inner.copilot_executor"):
        _ = [event async for event in ex.run_turn([_user("hi", "conv1")], [], "")]
    return [r for r in caplog.records if "copilot-sdk turn" in r.getMessage()]


@pytest.mark.parametrize("before_abort", ["interrupt", "refuse"])
async def test_user_abort_is_logged_at_info_without_traceback(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, before_abort: str
) -> None:
    (record,) = await _run_aborted_turn(monkeypatch, caplog, before_abort)
    assert record.levelno == logging.INFO
    assert record.exc_info is None


async def test_unexplained_abort_is_still_logged_as_an_error(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    (record,) = await _run_aborted_turn(monkeypatch, caplog, None)
    assert record.levelno == logging.ERROR
    assert record.exc_info is not None


async def test_session_close_mid_turn_is_logged_at_info_without_traceback(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    (record,) = await _run_aborted_turn(monkeypatch, caplog, "close")
    assert record.levelno == logging.INFO
    assert record.exc_info is None
