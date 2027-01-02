"""The permission mode of a running Copilot chat: changed on the page, reported by the terminal."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from omnigent._fork.copilot_running_mode import (
    SEEN_EFFORT,
    SEEN_MODE,
    SEEN_PERMISSION,
    moving_refusal,
)
from omnigent._fork.unattended import EXECUTION, LABEL, MODE
from omnigent._wrapper_labels import COPILOT_NATIVE_WRAPPER_VALUE, WRAPPER_LABEL_KEY
from omnigent.server.routes._sessions import helpers, orchestration
from omnigent.server.routes.scheduled_task_permissions import request_from_agent
from omnigent.stores.conversation_store import ROLE_APPROVAL_REQUIRED_LABEL_KEY
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from tests.server.helpers import create_test_agent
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
    before = {LABEL: form, MODE: "assisted", EXECUTION: "agent", SEEN_MODE: "assisted"}
    store.set_labels(session_id, before)
    return session_id, before


def _labels(store: SqlAlchemyConversationStore, session_id: str) -> dict[str, str]:
    session = store.get_conversation(session_id)
    assert session is not None
    keys = (LABEL, MODE, EXECUTION, SEEN_MODE, SEEN_PERMISSION, SEEN_EFFORT)
    return {key: session.labels[key] for key in keys if key in session.labels}


def _asked(runner: LiveRunner) -> list[dict[str, Any]]:
    return [body for _, body in runner.posts if body.get("type") == "permission_mode_change"]


@pytest.mark.parametrize("form", _FORMS)
@pytest.mark.parametrize(
    ("mode", "stored"),
    [
        ("manual", ("manual", "agent")),
        ("assisted", ("assisted", "agent")),
        # The approved plan goes on with the review the chat had.
        ("plan", ("assisted", "plan")),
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
    labels = {LABEL: form, MODE: stored[0], EXECUTION: stored[1]}
    assert _asked(live_runner) == [{"type": "permission_mode_change", "labels": labels}]
    assert _labels(store, session_id) == labels
    assert published == [(session_id, mode)]
    assert (answer.json()["labels"][MODE], answer.json()["labels"][EXECUTION]) == stored


@pytest.mark.parametrize(
    "seen",
    [
        {SEEN_MODE: "manual"},
        {SEEN_MODE: "manual+autopilot"},
        {SEEN_MODE: "plan", SEEN_PERMISSION: "manual"},
    ],
)
async def test_plan_does_not_bring_back_a_review_the_person_left_in_the_terminal(
    client: httpx.AsyncClient, db_uri: str, live_runner: LiveRunner, seen: str
) -> None:
    store = SqlAlchemyConversationStore(db_uri)
    session_id, _ = await _session(client, store, "copilot-native")
    store.set_labels(session_id, seen)

    answer = await client.patch(f"/v1/sessions/{session_id}", json={"permission_mode": "plan"})

    assert answer.status_code == 200, answer.text
    planned = {LABEL: "copilot-native", MODE: "manual", EXECUTION: "plan"}
    assert _labels(store, session_id) == planned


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
    during: list[tuple[dict[str, str], dict[str, str]]] = []

    async def forward(_id: str, _router: Any, event: dict[str, Any]) -> Any:
        during.append((event["labels"], _labels(store, session_id)))
        if runner_answer is None:
            return None
        return helpers._RunnerForwardResult(status_code=runner_answer, body="")

    monkeypatch.setattr(helpers, "_forward_session_change_to_runner", forward)
    answer = await client.patch(f"/v1/sessions/{session_id}", json={"permission_mode": "plan"})

    assert answer.status_code == (409 if runner_answer == 409 else 503), answer.text
    # A client that starts meanwhile already reads the new mode.
    planned = {LABEL: "copilot", MODE: "assisted", EXECUTION: "plan"}
    old = {key: before[key] for key in planned}
    # Without an answer the runner may have changed, so it gets the old labels back.
    asked = [planned, old] if runner_answer is None else [planned]
    assert during == [(labels, planned) for labels in asked]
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


@pytest.mark.parametrize(
    ("own", "chosen", "stored"),
    [
        ({}, "manual", "manual"),
        ({}, "allow-all", "manual"),
        ({"permission_mode": "assisted"}, "assisted", "assisted"),
        # The agent's file has become stricter since the chat started.
        ({"permission_mode": "manual"}, "assisted", "manual"),
    ],
)
async def test_plan_keeps_only_a_review_that_the_agent_allows(
    client: httpx.AsyncClient,
    db_uri: str,
    live_runner: LiveRunner,
    own: dict[str, str],
    chosen: str,
    stored: str,
) -> None:
    store = SqlAlchemyConversationStore(db_uri)
    session_id, _ = await _session(client, store, "copilot", config=own)
    store.set_labels(session_id, {MODE: chosen})

    answer = await client.patch(f"/v1/sessions/{session_id}", json={"permission_mode": "plan"})

    assert answer.status_code == 200, answer.text
    assert _labels(store, session_id) == {LABEL: "copilot", MODE: stored, EXECUTION: "plan"}


_ALLOW_ALL = {MODE: "allow-all", SEEN_MODE: "allow-all"}
_ROLE = {ROLE_APPROVAL_REQUIRED_LABEL_KEY: "1"}


@pytest.mark.parametrize(
    ("form", "chosen", "own", "from_agent", "permission", "refusal"),
    [
        ("copilot", {MODE: "manual"}, {}, False, "manual", None),
        ("copilot-native", {SEEN_MODE: "plan"}, {}, False, "assisted", None),
        # A person chose Allow all when the chat started; the goal does not add it.
        ("copilot-native", _ALLOW_ALL, {}, False, "allow-all", None),
        ("acp:copilot-cli", _ALLOW_ALL, {}, False, "allow-all", None),
        # The person chose less in the terminal since.
        ("copilot-native", {SEEN_MODE: "manual"}, {}, False, "manual", None),
        ("copilot-native", {SEEN_MODE: "manual+autopilot"}, {}, False, "manual", None),
        # Manual, and then Plan, which hides it on the page.
        (
            "copilot-native",
            {SEEN_MODE: "plan", SEEN_PERMISSION: "manual"},
            {},
            False,
            "manual",
            None,
        ),
        ("copilot-native", {MODE: "allow-all"}, {}, False, "assisted", None),
        ("acp:copilot-cli", {}, {}, False, None, "only with the permission mode Allow"),
        ("copilot", {}, {}, True, None, "is for a person to choose"),
        # The agent's file has become stricter since the chat started.
        ("copilot", {}, {"permission_mode": "manual"}, False, None, "doesn't allow"),
        *((form, _ROLE, {}, False, None, "Factory role") for form in _FORMS),
        ("copilot-native", _ROLE | _ALLOW_ALL, {}, False, None, "Factory role"),
    ],
)
async def test_a_goal_works_in_autopilot_with_the_review_the_chat_has(
    client: httpx.AsyncClient,
    db_uri: str,
    live_runner: LiveRunner,
    monkeypatch: pytest.MonkeyPatch,
    form: str,
    chosen: dict[str, str],
    own: dict[str, str],
    from_agent: bool,
    permission: str | None,
    refusal: str | None,
) -> None:
    store = SqlAlchemyConversationStore(db_uri)
    session_id, before = await _session(client, store, form, config=own)
    store.set_labels(session_id, chosen)
    published: list[tuple[str, str]] = []
    monkeypatch.setattr(helpers, "_publish_permission_mode", lambda *a: published.append(a))
    if from_agent:
        monkeypatch.setattr(
            f"{request_from_agent.__module__}.request_from_agent", lambda _request: True
        )

    answer = await client.patch(
        f"/v1/sessions/{session_id}", json={"permission_mode": "autopilot"}
    )

    if refusal is not None:
        assert answer.status_code == 400 and refusal in answer.text, answer.text
        assert (_asked(live_runner), published) == ([], [])
        expected = before | chosen
        expected.pop(ROLE_APPROVAL_REQUIRED_LABEL_KEY, None)
        assert _labels(store, session_id) == expected
        return
    assert answer.status_code == 200, answer.text
    labels = {LABEL: form, MODE: permission, EXECUTION: "autopilot"}
    assert _asked(live_runner) == [{"type": "permission_mode_change", "labels": labels}]
    assert _labels(store, session_id) == labels
    assert published == [(session_id, f"{permission}+autopilot")]


@pytest.mark.parametrize(
    ("worker", "own", "status"),
    [
        ("worker", "manual", 400),
        ("worker", "assisted", 200),
        # A sub-agent that Copilot started itself is in no file.
        ("mirrored", "assisted", 400),
    ],
)
async def test_the_limit_of_a_worker_is_its_own_file(
    client: httpx.AsyncClient,
    db_uri: str,
    live_runner: LiveRunner,
    worker: str,
    own: str,
    status: int,
) -> None:
    """The main agent's file allows more than the worker's."""
    store = SqlAlchemyConversationStore(db_uri)
    config = {"harness": "copilot", "permission_mode": own}
    agent = await create_test_agent(
        client,
        executor={"config": {"harness": "copilot"}},
        sub_agents=[{"name": "worker", "executor": {"config": config}}],
    )
    before = {LABEL: "copilot", MODE: "manual", EXECUTION: "agent"}
    session = store.create_conversation(
        kind="sub_agent",
        title=f"{worker}:one",
        agent_id=agent["id"],
        parent_conversation_id=agent["_session_id"],
        sub_agent_name=worker,
        labels=before,
    )

    answer = await client.patch(f"/v1/sessions/{session.id}", json={"permission_mode": "assisted"})

    assert answer.status_code == status, answer.text
    changed = before | {MODE: "assisted"}
    assert _labels(store, session.id) == (changed if status == 200 else before)


async def test_a_message_during_the_change_is_told_to_come_again(
    client: httpx.AsyncClient,
    db_uri: str,
    live_runner: LiveRunner,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = SqlAlchemyConversationStore(db_uri)
    session_id, _ = await _session(client, store, "copilot")
    content = [{"type": "input_text", "text": "go on"}]
    message = {"type": "message", "data": {"role": "user", "content": content}}
    during: list[httpx.Response] = []

    async def forward(*_args: Any) -> Any:
        during.append(await client.post(f"/v1/sessions/{session_id}/events", json=message))
        return helpers._RunnerForwardResult(status_code=200, body="")

    monkeypatch.setattr(helpers, "_forward_session_change_to_runner", forward)
    answer = await client.patch(f"/v1/sessions/{session_id}", json={"permission_mode": "plan"})

    assert answer.status_code == 200, answer.text
    [refused] = during
    assert refused.status_code == 409, refused.text
    assert "The mode is being changed; send it again in a moment." in refused.text
    assert moving_refusal(session_id) is None


async def test_api_message_to_copilot_mirrored_subagent_is_refused(
    client: httpx.AsyncClient,
    db_uri: str,
    live_runner: LiveRunner,
) -> None:
    """Mirrored Copilot sub-agent children are read-only over the events API too."""
    store = SqlAlchemyConversationStore(db_uri)
    parent_id, _ = await _session(client, store, "copilot-native")
    parent = store.get_conversation(parent_id)
    assert parent is not None
    child = store.create_conversation(
        kind="sub_agent",
        title="worker:sub_1",
        agent_id=parent.agent_id,
        parent_conversation_id=parent_id,
        labels={"omnigent.acp.subagent_id": "sub_1"},
    )
    message = {
        "type": "message",
        "data": {"role": "user", "content": [{"type": "input_text", "text": "ping"}]},
    }
    answer = await client.post(f"/v1/sessions/{child.id}/events", json=message)
    assert answer.status_code == 409, answer.text
    assert "GitHub Copilot sub-agents are read-only" in answer.text

    # Mirroring events from the forwarder still succeed on the same child.
    mirrored = await client.post(
        f"/v1/sessions/{child.id}/events",
        json={
            "type": "external_assistant_message",
            "data": {"agent": "worker", "text": "hello"},
        },
    )
    assert mirrored.status_code == 202, mirrored.text

    # Clients cannot bypass read-only enforcement by PATCHing the mirror label away.
    patch_resp = await client.patch(
        f"/v1/sessions/{child.id}",
        json={"labels": {"omnigent.acp.subagent_id": ""}},
    )
    assert patch_resp.status_code == 400, patch_resp.text
    after_patch = await client.post(f"/v1/sessions/{child.id}/events", json=message)
    assert after_patch.status_code == 409, after_patch.text


async def test_top_level_fork_retaining_mirror_label_still_accepts_messages(
    client: httpx.AsyncClient,
    db_uri: str,
    live_runner: LiveRunner,
) -> None:
    """Top-level sessions (e.g. forks) retaining the mirror label are not rejected as read-only."""
    store = SqlAlchemyConversationStore(db_uri)
    session_id, _ = await _session(client, store, "copilot-native")
    store.set_labels(session_id, {"omnigent.acp.subagent_id": "sub_1"})

    message = {
        "type": "message",
        "data": {"role": "user", "content": [{"type": "input_text", "text": "ping"}]},
    }
    answer = await client.post(f"/v1/sessions/{session_id}/events", json=message)
    assert answer.status_code != 409, answer.text


@pytest.mark.parametrize(
    ("base_harness", "override_harness"),
    [("claude-sdk", "copilot"), ("codex", "copilot-native")],
)
async def test_api_message_to_copilot_overridden_parent_subagent_is_refused(
    client: httpx.AsyncClient,
    db_uri: str,
    live_runner: LiveRunner,
    base_harness: str,
    override_harness: str,
) -> None:
    """A mirrored child inherits read-only status from its parent's effective harness override."""
    store = SqlAlchemyConversationStore(db_uri)
    agent = await create_test_agent(
        client, executor={"type": "omnigent", "config": {"harness": base_harness}}
    )
    parent = store.create_conversation(
        kind="default",
        title="overridden-parent",
        agent_id=agent["id"],
        harness_override=override_harness,
    )
    child = store.create_conversation(
        kind="sub_agent",
        title="worker:sub_override",
        agent_id=parent.agent_id,
        parent_conversation_id=parent.id,
        labels={"omnigent.acp.subagent_id": "sub_override"},
    )
    message = {
        "type": "message",
        "data": {"role": "user", "content": [{"type": "input_text", "text": "ping"}]},
    }
    answer = await client.post(f"/v1/sessions/{child.id}/events", json=message)
    assert answer.status_code == 409, answer.text
    assert "GitHub Copilot sub-agents are read-only" in answer.text


@pytest.mark.parametrize("form", ["copilot", "acp:copilot-cli"])
async def test_the_sdk_and_acp_report_that_a_plan_was_left(
    client: httpx.AsyncClient, db_uri: str, live_runner: LiveRunner, form: str
) -> None:
    store = SqlAlchemyConversationStore(db_uri)
    session_id, before = await _session(client, store, form)
    for mode, status in (("assisted", 202), ("assisted+autopilot", 202), ("yolo", 400)):
        answer = await client.post(
            f"/v1/sessions/{session_id}/events",
            json={"type": "external_permission_mode_change", "data": {"permission_mode": mode}},
        )
        assert answer.status_code == status, answer.text
        seen = mode if status == 202 else "assisted+autopilot"
        assert _labels(store, session_id) == before | {SEEN_MODE: seen}


@pytest.mark.parametrize("form", _FORMS)
@pytest.mark.parametrize(
    ("permission", "stored", "report", "goes_on"),
    [
        ("assisted", "plan", {"permission_mode": "assisted", "plan_left": True}, "agent"),
        # Shown as Allow all in the plan as well.
        ("allow-all", "plan", {"permission_mode": "allow-all", "plan_left": True}, "agent"),
        ("allow-all", "plan", {"permission_mode": "allow-all"}, "plan"),
        # Nobody chose Autopilot, and no report makes the permission mode looser.
        ("manual", "plan", {"permission_mode": "manual+autopilot"}, "plan"),
        ("manual", "plan", {"permission_mode": "allow-all", "plan_left": True}, "agent"),
        ("manual", "plan", {"permission_mode": "manual", "plan_left": "yes"}, "plan"),
        ("manual", "autopilot", {"permission_mode": "manual", "plan_left": True}, "autopilot"),
        # Chosen again in the terminal, for example after an approved plan. Allow all hides it.
        ("assisted", "agent", {"permission_mode": "plan", "plan_again": True}, "plan"),
        ("allow-all", "agent", {"permission_mode": "allow-all", "plan_again": True}, "plan"),
        ("assisted", "autopilot", {"permission_mode": "plan", "plan_again": True}, "plan"),
        ("assisted", "agent", {"permission_mode": "plan", "plan_again": "yes"}, "agent"),
    ],
)
async def test_the_next_start_goes_on_behind_an_approved_plan(
    client: httpx.AsyncClient,
    db_uri: str,
    live_runner: LiveRunner,
    form: str,
    permission: str,
    stored: str,
    report: dict[str, Any],
    goes_on: str,
) -> None:
    store = SqlAlchemyConversationStore(db_uri)
    session_id, _ = await _session(client, store, form)
    store.set_labels(session_id, {MODE: permission, EXECUTION: stored})
    answer = await client.post(
        f"/v1/sessions/{session_id}/events",
        json={"type": "external_permission_mode_change", "data": report},
    )
    assert answer.is_success, answer.text
    assert _labels(store, session_id) == {
        LABEL: form,
        MODE: permission,
        EXECUTION: goes_on,
        SEEN_MODE: report["permission_mode"],
    }


async def test_a_plan_chosen_again_is_not_left_by_the_report_of_the_plan_before(
    client: httpx.AsyncClient,
    db_uri: str,
    live_runner: LiveRunner,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = SqlAlchemyConversationStore(db_uri)
    session_id, _ = await _session(client, store, "copilot-native")

    async def forward(*_args: Any) -> Any:
        late = await client.post(
            f"/v1/sessions/{session_id}/events",
            json={
                "type": "external_permission_mode_change",
                "data": {"permission_mode": "assisted", "plan_left": True},
            },
        )
        assert late.is_success, late.text
        return helpers._RunnerForwardResult(status_code=200, body="")

    monkeypatch.setattr(helpers, "_forward_session_change_to_runner", forward)
    answer = await client.patch(f"/v1/sessions/{session_id}", json={"permission_mode": "plan"})
    assert answer.status_code == 200, answer.text
    assert _labels(store, session_id)[EXECUTION] == "plan"


# A custom agent on the terminal has no wrapper label.
@pytest.mark.parametrize("wrapper", [COPILOT_NATIVE_WRAPPER_VALUE, None, "claude-code-native-ui"])
async def test_a_mode_changed_in_the_terminal_is_shown_and_gives_no_right(
    client: httpx.AsyncClient, db_uri: str, live_runner: LiveRunner, wrapper: str | None
) -> None:
    store = SqlAlchemyConversationStore(db_uri)
    session_id, before = await _session(client, store, "copilot-native")
    if wrapper:
        store.set_labels(session_id, {WRAPPER_LABEL_KEY: wrapper})

    async def report(
        mode: str, effort: str | None, permission: str | None = None
    ) -> httpx.Response:
        data = {
            "permission_mode": mode,
            "reasoning_effort": effort,
            "terminal_permission": permission,
        }
        return await client.post(
            f"/v1/sessions/{session_id}/events",
            json={"type": "external_permission_mode_change", "data": data},
        )

    first = await report("allow-all", "high")
    if wrapper == "claude-code-native-ui":
        assert first.status_code == 400, first.text  # Claude Code has no such mode
        return
    assert first.is_success, first.text
    assert _labels(store, session_id) == before | {SEEN_MODE: "allow-all", SEEN_EFFORT: "high"}
    assert (await report("plan", "unheard-of", "unheard-of")).is_success
    assert _labels(store, session_id) == before | {SEEN_MODE: "plan"}
    assert (await report("plan", None, "manual")).is_success
    assert _labels(store, session_id) == before | {SEEN_MODE: "plan", SEEN_PERMISSION: "manual"}
    assert (await report("yolo", None)).status_code == 400
