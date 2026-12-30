"""A command typed for the terminal's program does not hold up ``/clear`` and ``/rewind``."""

from __future__ import annotations

import httpx
import pytest

from omnigent._fork import patches
from omnigent.runtime import pending_inputs
from omnigent.server.routes._sessions import orchestration
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from tests.server.integration._session_continuation import (
    LiveRunner,
    create_placed_session,
    resolve_harness_as,
)
from tests.server.integration._session_continuation import (
    live_runner as live_runner,
)

patches.install()


@pytest.fixture(autouse=True)
def _no_entries() -> None:
    pending_inputs.reset_for_tests()


def _sent(session_id: str, text: str, stage: str, stable_id: str | None = None) -> None:
    content = [{"type": "input_text", "text": text}]
    pending_id = pending_inputs.record(session_id, content, stable_id=stable_id)
    if stage != "server_queued":
        pending_inputs.mark_delivery_stage(session_id, pending_id, stage)  # type: ignore[arg-type]


def _later(monkeypatch: pytest.MonkeyPatch, seconds: float) -> None:
    now = pending_inputs._now() + seconds
    monkeypatch.setattr(pending_inputs, "_now", lambda: now)


@pytest.mark.parametrize(
    ("sent", "waits"),
    [
        ([("/context", "forward_accepted")], False),
        # Its runner may still have to start.
        ([("/context", "server_queued")], True),
        ([("/context", "forward_requested")], True),
        ([("fix the login", "forward_accepted")], True),
        ([("/context", "forward_accepted"), ("fix it", "forward_accepted")], True),
        ([("!ls", "forward_accepted")], True),
        ([], False),
    ],
)
def test_only_a_command_that_the_runner_has_is_not_waited_for(
    monkeypatch: pytest.MonkeyPatch, sent: list[tuple[str, str]], waits: bool
) -> None:
    for text, stage in sent:
        _sent("conv_a", text, stage)
    _later(monkeypatch, 31)
    assert pending_inputs.has_pending("conv_a") is waits
    # The session list's row reads the same.
    status = orchestration._list_status_with_starting("idle", "conv_a")
    assert status == ("running" if waits else "idle")


@pytest.mark.parametrize(
    "text",
    ["/etc/hosts is wrong, fix it", "/home is full, clean it", "/review the login", "/context"],
)
def test_a_text_that_begins_with_a_slash_can_be_a_message(
    monkeypatch: pytest.MonkeyPatch, text: str
) -> None:
    """``/rewind`` and ``/clear`` went past it, and the old terminal worked on."""
    stable_id = "a" * 32
    _sent("conv_a", text, "forward_accepted", stable_id)
    _later(monkeypatch, 29)
    assert pending_inputs.has_pending("conv_a")
    # The runner holds it back while the terminal starts.
    assert pending_inputs.mark_delivery_held("conv_a", stable_id)
    _later(monkeypatch, 29)
    assert pending_inputs.has_pending("conv_a")
    _later(monkeypatch, 2)
    assert not pending_inputs.has_pending("conv_a")


@pytest.mark.parametrize(("text", "status"), [("/context", 202), ("fix the login", 400)])
async def test_clear_works_after_a_terminal_command(
    client: httpx.AsyncClient,
    db_uri: str,
    live_runner: LiveRunner,
    monkeypatch: pytest.MonkeyPatch,
    text: str,
    status: int,
) -> None:
    resolve_harness_as(monkeypatch, "copilot-native")
    session_id = await create_placed_session(client, SqlAlchemyConversationStore(db_uri))
    _sent(session_id, text, "forward_accepted")
    _later(monkeypatch, 31)
    answer = await client.post(
        f"/v1/sessions/{session_id}/events", json={"type": "clear", "data": {}}
    )
    assert answer.status_code == status, answer.text
    assert bool(live_runner.superseded) is (status == 202)
