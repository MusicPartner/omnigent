"""``/clear`` and ``/rewind`` for harnesses that read the chat's history from Omnigent."""

from __future__ import annotations

import httpx
import pytest

from omnigent._fork.unattended import EXECUTION, LABEL, MODE
from omnigent._wrapper_labels import COPILOT_NATIVE_WRAPPER_VALUE, WRAPPER_LABEL_KEY
from omnigent.server.routes.sessions import routes_events
from omnigent.stores.conversation_store import FORK_CARRY_HISTORY_LABEL_KEY
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from tests.server.integration._session_continuation import (
    LiveRunner,
    create_placed_session,
    message_texts,
    resolve_harness_as,
)
from tests.server.integration._session_continuation import (
    live_runner as live_runner,
)

pytestmark = pytest.mark.asyncio

_HARNESSES = ["copilot", "acp", "acp:copilot-cli"]


@pytest.mark.parametrize("harness", _HARNESSES)
@pytest.mark.parametrize(
    ("command", "kept"), [("clear", []), ("rewind", ["Q1", "A1"])], ids=["clear", "rewind"]
)
async def test_the_work_continues_in_a_new_session_with_the_same_mode(
    client: httpx.AsyncClient,
    db_uri: str,
    live_runner: LiveRunner,
    monkeypatch: pytest.MonkeyPatch,
    harness: str,
    command: str,
    kept: list[str],
) -> None:
    resolve_harness_as(monkeypatch, harness)
    store = SqlAlchemyConversationStore(db_uri)
    source_id = await create_placed_session(client, store)
    mode = {LABEL: harness, MODE: "assisted", EXECUTION: "plan"}
    store.set_labels(source_id, mode)
    second_prompt = store.list_items(source_id).data[2].id

    if command == "clear":
        answer = await client.post(
            f"/v1/sessions/{source_id}/events", json={"type": "clear", "data": {}}
        )
    else:
        answer = await client.post(
            f"/v1/sessions/{source_id}/rewind", json={"item_id": second_prompt}
        )

    assert answer.status_code in (200, 202), answer.text
    new_id = answer.json()["session_id"]
    assert message_texts(store, new_id) == kept
    assert live_runner.superseded == [(source_id, new_id, command)]
    continued = store.get_conversation(new_id)
    assert continued is not None
    assert {key: continued.labels.get(key) for key in mode} == mode


@pytest.mark.parametrize("recording", [None, "", "5f0c6f0e-6a51-4d1b-9f5e-0f6f4c1f7c11"])
async def test_a_cleared_terminal_resumes_what_copilot_wrote_since(
    client: httpx.AsyncClient,
    db_uri: str,
    live_runner: LiveRunner,
    monkeypatch: pytest.MonkeyPatch,
    recording: str | None,
) -> None:
    resolve_harness_as(monkeypatch, "copilot-native")
    store = SqlAlchemyConversationStore(db_uri)
    source_id = await create_placed_session(client, store)
    store.set_labels(source_id, {WRAPPER_LABEL_KEY: COPILOT_NATIVE_WRAPPER_VALUE})
    at_start: list[str | None] = []

    def note_native_id() -> None:
        started = store.get_conversation(live_runner.posts[-1][1]["session_id"])
        assert started is not None
        at_start.append(started.external_session_id)

    live_runner.on_session_init = note_native_id
    monkeypatch.setattr(routes_events, "recording_to_resume", lambda _release: recording)
    answer = await client.post(
        f"/v1/sessions/{source_id}/events", json={"type": "clear", "data": {}}
    )

    assert answer.status_code in (200, 202), answer.text
    new_id = answer.json()["session_id"]
    assert live_runner.superseded == [(source_id, new_id, "clear")]
    said = message_texts(store, source_id)[-1]
    assert ("ended by `/clear`" in said, "`/new`" in said) == (
        recording is None,
        recording is not None,
    )
    # The runner starts the terminal at once, so the id must be there before.
    assert at_start == [recording or None]
    # The runner tells `omnigent copilot`, which showed the old terminal, where to go on.
    told = {"type": "clear", "continued_from": source_id}
    assert live_runner.posts[-1] == (f"/v1/sessions/{new_id}/events", told)


async def test_a_rewound_terminal_gets_the_shorter_history_and_not_the_old_recording(
    client: httpx.AsyncClient,
    db_uri: str,
    live_runner: LiveRunner,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Copilot's recording holds the whole chat and cannot be cut at a prompt."""
    resolve_harness_as(monkeypatch, "copilot-native")
    store = SqlAlchemyConversationStore(db_uri)
    copilot = {"type": "omnigent", "config": {"harness": "copilot-native"}}
    source_id = await create_placed_session(client, store, executor=copilot)
    store.set_labels(source_id, {WRAPPER_LABEL_KEY: COPILOT_NATIVE_WRAPPER_VALUE})
    store.set_external_session_id(source_id, "5f0c6f0e-6a51-4d1b-9f5e-0f6f4c1f7c11")
    prompt = store.list_items(source_id).data[2].id

    answer = await client.post(f"/v1/sessions/{source_id}/rewind", json={"item_id": prompt})

    assert answer.status_code in (200, 202), answer.text
    new_id = answer.json()["session_id"]
    assert message_texts(store, new_id) == ["Q1", "A1"]
    rewound = store.get_conversation(new_id)
    assert rewound is not None
    assert rewound.external_session_id is None
    # The runner puts the history in front of the first message.
    assert rewound.labels[FORK_CARRY_HISTORY_LABEL_KEY] == "1"
