"""The permission mode of a running Copilot chat: changed on the page, reported by the terminal."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from omnigent._fork.copilot_running_mode import SEEN_EFFORT, SEEN_MODE
from omnigent._fork.unattended import EXECUTION, LABEL, MODE
from omnigent._wrapper_labels import COPILOT_NATIVE_WRAPPER_VALUE, WRAPPER_LABEL_KEY
from omnigent.server.routes._sessions import helpers, orchestration
from omnigent.server.routes.scheduled_task_permissions import request_from_agent
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from tests.server.integration._session_continuation import (
    LiveRunner,
    create_placed_session,
)
from tests.server.integration._session_continuation import (
    live_runner as live_runner,
)

pytestmark = pytest.mark.asyncio

_FORMS = ["copilot", "acp:copilot-cli", "copilot-native"]


async def _session(
    client: httpx.AsyncClient, store: SqlAlchemyConversationStore, form: str, **placed: Any
) -> tuple[str, dict[str, str]]:
    session_id = await create_placed_session(
        client,
        store,
        executor={"config": {"harness": form, **placed.pop("config", {})}},
        **placed,
    )
    before = {LABEL: form, MODE: "assisted", EXECUTION: "agent", SEEN_MODE: "manual"}
    store.set_labels(session_id, before)
    return session_id, before


def _labels(store: SqlAlchemyConversationStore, session_id: str) -> dict[str, str]:
    session = store.get_conversation(session_id)
    assert session is not None
    keys = (LABEL, MODE, EXECUTION, SEEN_MODE, SEEN_EFFORT)
    return {key: session.labels[key] for key in keys if key in session.labels}


def _asked(runner: LiveRunner) -> list[dict[str, Any]]:
    return [body for _, body in runner.posts if body.get("type") == "permission_mode_change"]


@pytest.mark.parametrize("form", _FORMS)
@pytest.mark.parametrize(
    ("mode", "stored"),
    [
        ("manual", ("manual", "agent")),
        ("assisted", ("assisted", "agent")),
        ("plan", ("manual", "plan")),
    ],
)
async def test_the_next_start_runs_in_the_mode_a_person_picks(
    client: httpx.AsyncClient,
    db_uri: str,
    live_runner: LiveRunner,
    monkeypatch: pytest.MonkeyPatch,
    form: str,
    mode: str,
    stored: tuple[str, str],
) -> None:
    store = SqlAlchemyConversationStore(db_uri)
    session_id, _ = await _session(client, store, form)
    published: list[tuple[str, str]] = []
    monkeypatch.setattr(helpers, "_publish_permission_mode", lambda *a: published.append(a))

    answer = await client.patch(f"/v1/sessions/{session_id}", json={"permission_mode": mode})

    assert answer.status_code == 200, answer.text
    assert _asked(live_runner) == [{"type": "permission_mode_change", "permission_mode": mode}]
    assert _labels(store, session_id) == {LABEL: form, MODE: stored[0], EXECUTION: stored[1]}
    assert published == [(session_id, mode)]
    assert (answer.json()["labels"][MODE], answer.json()["labels"][EXECUTION]) == stored


@pytest.mark.parametrize("runner_answer", [204, 409, 500, None])
async def test_a_refusal_keeps_the_mode(
    client: httpx.AsyncClient,
    db_uri: str,
    live_runner: LiveRunner,
    monkeypatch: pytest.MonkeyPatch,
    runner_answer: int | None,
) -> None:
    """204 is an older runner, and ``None`` one that is not connected."""
    store = SqlAlchemyConversationStore(db_uri)
    session_id, before = await _session(client, store, "copilot")
    during: list[tuple[str, dict[str, str]]] = []

    async def forward(_id: str, _router: Any, event: dict[str, Any]) -> Any:
        during.append((event["permission_mode"], _labels(store, session_id)))
        if runner_answer is None:
            return None
        return helpers._RunnerForwardResult(status_code=runner_answer, body="")

    monkeypatch.setattr(helpers, "_forward_session_change_to_runner", forward)
    answer = await client.patch(f"/v1/sessions/{session_id}", json={"permission_mode": "plan"})

    assert answer.status_code == (409 if runner_answer == 409 else 503), answer.text
    # A client that starts meanwhile already reads the new mode.
    planned = {LABEL: "copilot", MODE: "manual", EXECUTION: "plan"}
    # Without an answer the runner may have changed, so it is asked for the old mode.
    asked = ["plan", "assisted"] if runner_answer is None else ["plan"]
    assert during == [(mode, planned) for mode in asked]
    assert _labels(store, session_id) == before


@pytest.mark.parametrize("busy", ["running", "starting", "moving"])
async def test_a_chat_at_work_keeps_its_mode(
    client: httpx.AsyncClient,
    db_uri: str,
    live_runner: LiveRunner,
    monkeypatch: pytest.MonkeyPatch,
    busy: str,
) -> None:
    store = SqlAlchemyConversationStore(db_uri)
    session_id, before = await _session(client, store, "copilot-native")
    if busy == "running":
        monkeypatch.setattr(helpers, "_session_status_from_cache", lambda *_: "running")
    else:
        monkeypatch.setattr(orchestration, f"_session_is_{busy}", lambda _id: True)

    answer = await client.patch(f"/v1/sessions/{session_id}", json={"permission_mode": "plan"})

    assert answer.status_code == 409, answer.text
    assert (_asked(live_runner), _labels(store, session_id)) == ([], before)


@pytest.mark.parametrize(
    ("form", "config", "mode", "from_agent"),
    [
        ("copilot", {}, "allow-all", False),
        ("copilot", {}, "acceptEdits", False),
        # The agent's own mode is the limit, as at the start.
        ("copilot", {"permission_mode": "manual"}, "assisted", False),
        ("copilot-native", {}, "assisted", True),
        ("openai-agents", {}, "manual", False),
        ("acp:example", {}, "manual", False),
    ],
)
async def test_a_mode_that_is_not_for_this_chat_is_refused(
    client: httpx.AsyncClient,
    db_uri: str,
    live_runner: LiveRunner,
    monkeypatch: pytest.MonkeyPatch,
    form: str,
    config: dict[str, str],
    mode: str,
    from_agent: bool,
) -> None:
    store = SqlAlchemyConversationStore(db_uri)
    session_id, before = await _session(client, store, form, config=config)
    if from_agent:
        monkeypatch.setattr(
            f"{request_from_agent.__module__}.request_from_agent", lambda _request: True
        )

    answer = await client.patch(f"/v1/sessions/{session_id}", json={"permission_mode": mode})

    assert answer.status_code in (400, 403), answer.text
    assert (_asked(live_runner), _labels(store, session_id)) == ([], before)


@pytest.mark.parametrize("wrapper", [COPILOT_NATIVE_WRAPPER_VALUE, "claude-code-native-ui"])
async def test_a_mode_changed_in_the_terminal_is_shown_and_gives_no_right(
    client: httpx.AsyncClient, db_uri: str, live_runner: LiveRunner, wrapper: str
) -> None:
    store = SqlAlchemyConversationStore(db_uri)
    session_id, before = await _session(client, store, "copilot-native")
    store.set_labels(session_id, {WRAPPER_LABEL_KEY: wrapper})

    async def report(mode: str, effort: str | None) -> httpx.Response:
        data = {"permission_mode": mode, "reasoning_effort": effort}
        return await client.post(
            f"/v1/sessions/{session_id}/events",
            json={"type": "external_permission_mode_change", "data": data},
        )

    first = await report("allow-all", "high")
    if wrapper != COPILOT_NATIVE_WRAPPER_VALUE:
        assert first.status_code == 400, first.text  # Claude Code has no such mode
        return
    assert first.is_success, first.text
    assert _labels(store, session_id) == before | {SEEN_MODE: "allow-all", SEEN_EFFORT: "high"}
    assert (await report("plan", "unheard-of")).is_success
    assert _labels(store, session_id) == before | {SEEN_MODE: "plan"}
    assert (await report("yolo", None)).status_code == 400
