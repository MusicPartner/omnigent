"""How "Manual" reaches Claude Code: an untouched New Chat picker, and a fork's mode pick."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from omnigent.native.permission_modes import PERMISSION_LAUNCH_ARGS
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from tests.server.helpers import create_test_agent

_UNTOUCHED = {"automatic_approval": False, "terminal_launch_args": None}
_MANUAL = PERMISSION_LAUNCH_ARGS["claude-native"]["default"]


@pytest.mark.parametrize(
    ("own_mode", "extra", "expected"),
    [
        pytest.param(None, _UNTOUCHED, _MANUAL, id="no-mode-untouched"),
        pytest.param(
            "acceptEdits",
            _UNTOUCHED,
            ["--permission-mode", "acceptEdits"],
            id="own-mode-untouched",
        ),
        pytest.param("plan", _UNTOUCHED, ["--permission-mode", "plan"], id="own-plan-untouched"),
        pytest.param(
            "plan", {"terminal_launch_args": _MANUAL}, _MANUAL, id="own-mode-picked-manual"
        ),
        pytest.param(None, {}, None, id="no-mode-api-create"),
        pytest.param(None, {"automatic_approval": False}, None, id="no-mode-plain-opt-out"),
    ],
)
async def test_untouched_manual_yields_to_the_agent_file(
    client: httpx.AsyncClient,
    own_mode: str | None,
    extra: dict[str, Any],  # type: ignore[explicit-any]
    expected: list[str] | None,
) -> None:
    config = {"harness": "claude-native"}
    if own_mode is not None:
        config["permission_mode"] = own_mode
    agent = await create_test_agent(client, executor={"type": "omnigent", "config": config})

    created = await client.post("/v1/sessions", json={"agent_id": agent["id"], **extra})

    assert created.status_code == 201, created.text
    assert created.json()["terminal_launch_args"] == expected


_RESTRICTED = ["--disallowedTools", "Bash(rm:*)", "--add-dir", "/x"]
_PLAN = ["--permission-mode", "plan"]
_MODE_LABEL = "omnigent.claude_native.permission_mode"


@pytest.mark.parametrize(
    ("source_args", "sent", "expected"),
    [
        # ``sent`` is what the fork dialog posts; ``None`` sends no launch args.
        pytest.param(_RESTRICTED, _MANUAL, [*_RESTRICTED, *_MANUAL], id="untouched-no-mode"),
        pytest.param(
            [*_RESTRICTED, *_PLAN], None, [*_RESTRICTED, *_PLAN], id="untouched-with-mode"
        ),
        pytest.param(_RESTRICTED, _PLAN, [*_RESTRICTED, *_PLAN], id="picked-no-mode"),
        pytest.param(
            [*_PLAN, *_RESTRICTED], _MANUAL, [*_RESTRICTED, *_MANUAL], id="picked-over-mode"
        ),
        pytest.param(
            ["--permission-mode=plan", *_RESTRICTED],
            _MANUAL,
            [*_RESTRICTED, *_MANUAL],
            id="picked-over-one-word-mode",
        ),
        pytest.param(
            ["--dangerously-skip-permissions", *_RESTRICTED],
            _MANUAL,
            [*_RESTRICTED, *_MANUAL],
            id="picked-over-skip-flag",
        ),
        pytest.param([], _PLAN, _PLAN, id="source-without-args"),
        pytest.param(
            _RESTRICTED, ["--model", "opus"], ["--model", "opus"], id="other-args-replace"
        ),
    ],
)
async def test_fork_mode_pick_keeps_the_source_arguments(
    client: httpx.AsyncClient,
    source_args: list[str],
    sent: list[str] | None,
    expected: list[str],
) -> None:
    config = {"harness": "claude-native"}
    agent = await create_test_agent(client, executor={"type": "omnigent", "config": config})
    source = await client.post(
        "/v1/sessions", json={"agent_id": agent["id"], "terminal_launch_args": source_args}
    )
    assert source.status_code == 201, source.text

    body = {} if sent is None else {"terminal_launch_args": sent}
    fork = await client.post(f"/v1/sessions/{source.json()['id']}/fork", json=body)

    assert fork.status_code == 201, fork.text
    stored = (await client.get(f"/v1/sessions/{fork.json()['id']}")).json()
    assert stored["terminal_launch_args"] == expected
    # The pick is still the recorded mode, which a bind to another host rebuilds from.
    if sent in PERMISSION_LAUNCH_ARGS["claude-native"].values():
        assert stored["labels"][_MODE_LABEL] == sent[1]


@pytest.mark.parametrize(
    ("labels", "source_args", "extra", "expected"),
    [
        pytest.param({}, ["--add-dir", "/x", "--", "hi"], {}, "merged", id="before-terminator"),
        pytest.param(
            {"omnigent.role_approval_required": "1"}, _RESTRICTED, {}, "pair", id="factory-role"
        ),
        pytest.param(
            {}, _RESTRICTED, {"copy_terminal_launch_args": False}, "pair", id="agent-switch"
        ),
        pytest.param({}, _RESTRICTED, {"continue_source": True}, "pair", id="continuation"),
    ],
)
def test_store_adds_the_mode_only_to_a_plain_same_agent_fork(
    db_uri: str,
    labels: dict[str, str],
    source_args: list[str],
    extra: dict[str, Any],  # type: ignore[explicit-any]
    expected: str,
) -> None:
    store = SqlAlchemyConversationStore(db_uri)
    source = store.create_conversation(terminal_launch_args=source_args)
    if labels:
        store.set_labels(source.id, labels)

    fork = store.fork_conversation(
        source.id,
        override_terminal_launch_args=_MANUAL,
        override_terminal_launch_args_set=True,
        **extra,
    )

    merged = ["--add-dir", "/x", *_MANUAL, "--", "hi"]
    assert fork.terminal_launch_args == (merged if expected == "merged" else _MANUAL)
