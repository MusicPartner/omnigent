"""How "Manual" reaches Claude Code: an untouched New Chat picker, and a fork's launch args."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from omnigent._fork.project_connection_fork import connect_fork
from omnigent.native.permission_modes import PERMISSION_LAUNCH_ARGS
from omnigent.project_connections import ProjectConnectionError
from omnigent.server.routes._sessions.helpers import _claude_args_without_permission_mode
from omnigent.server.scheduled.source_session import copy_session
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from tests.server.helpers import create_test_agent
from tests.test_fork_review_enforce import _config, _Flags, _Projects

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


@pytest.mark.parametrize(
    ("source_args", "sent", "expected"),
    [
        # ``sent`` is what the fork dialog posts; ``None`` sends no launch args.
        pytest.param(
            _RESTRICTED, [*_RESTRICTED, *_MANUAL], [*_RESTRICTED, *_MANUAL], id="untouched-no-mode"
        ),
        pytest.param(
            [*_RESTRICTED, *_PLAN], None, [*_RESTRICTED, *_PLAN], id="untouched-with-mode"
        ),
        pytest.param(
            _RESTRICTED, [*_RESTRICTED, *_PLAN], [*_RESTRICTED, *_PLAN], id="picked-no-mode"
        ),
        pytest.param(
            [*_PLAN, *_RESTRICTED],
            [*_RESTRICTED, *_MANUAL],
            [*_RESTRICTED, *_MANUAL],
            id="picked-over-mode",
        ),
    ],
)
async def test_fork_with_the_dialogs_list_keeps_the_source_arguments(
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
    # A bind to another host drops args that match the source's apart from the mode.
    assert _claude_args_without_permission_mode(
        stored["terminal_launch_args"]
    ) == _claude_args_without_permission_mode(source_args)


@pytest.mark.parametrize(
    "sent", [None, ["--settings", "my.json", *_MANUAL]], ids=["copied", "sent"]
)
async def test_a_fork_with_its_own_settings_is_still_refused_by_an_enforced_connection(
    sent: list[str] | None,
) -> None:
    source = SimpleNamespace(
        labels={}, terminal_launch_args=["--settings", "my.json"], harness_override=None
    )
    state = SimpleNamespace(feature_flags=_Flags())

    with pytest.raises(ProjectConnectionError, match="--settings"):
        await connect_fork(
            request=SimpleNamespace(headers={}, app=SimpleNamespace(state=state)),
            project_store=_Projects(_config("claude")),
            project_id="p1",
            user_id="alice",
            source=source,
            switching_agent=False,
            base_agent=SimpleNamespace(id="agent-1", bundle_location=None),
            agent_cache=None,
            continuation_harness="claude-native",
            copy_model_settings=True,
            launch_args=(sent, sent is not None),
            dropped_label_keys=frozenset(),
            extra_labels={},
        )


@pytest.mark.parametrize(
    ("source_args", "run_args"),
    [
        pytest.param(["--allowedTools", "Bash"], _MANUAL, id="claude-source"),
        pytest.param(["--sandbox", "read-only"], _PLAN, id="codex-source-claude-task"),
        pytest.param(["--allowedTools", "Bash"], None, id="task-without-a-mode"),
    ],
)
def test_a_scheduled_run_from_a_session_takes_none_of_its_arguments(
    db_uri: str, source_args: list[str], run_args: list[str] | None
) -> None:
    store = SqlAlchemyConversationStore(db_uri)
    source = store.create_conversation(agent_id=None, terminal_launch_args=source_args)

    run = copy_session(
        conversation_store=store,
        file_store=None,
        artifact_store=None,
        source_id=source.id,
        title="nightly",
        agent_id="0" * 32,
        created_by=None,
        project_id=None,
        carry_history_into_native=False,
        terminal_launch_args=run_args,
        override_terminal_launch_args=True,
    )

    assert run.terminal_launch_args == run_args
