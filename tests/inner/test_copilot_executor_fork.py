"""Fork-owned tests for copilot_executor, kept out of the upstream test file."""

from __future__ import annotations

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
