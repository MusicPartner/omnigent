"""The to-do list and the title that an agent reports for its own session."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from omnigent._fork import patches
from omnigent._fork.copilot_session_report import (
    SESSION_REPORT_FRAME,
    WARNING_CODE,
    SessionReport,
    SessionReportFrame,
    acp_report,
    post_session_report,
    sdk_report,
)
from omnigent.inner.acp_executor import AcpAgentConfig, AcpExecutor
from omnigent.inner.copilot_executor import CopilotExecutor
from omnigent.inner.executor import ExecutorConfig
from omnigent.native.session_todos import validate_session_todos
from omnigent.runtime.harnesses._executor_adapter import ExecutorAdapter
from tests.inner.test_copilot_executor import _install_fake_copilot, _user

patches.install()


def _shown(text: str, status: str) -> dict[str, str]:
    return {"content": text, "status": status, "activeForm": text}


def _session(rows: list[tuple[str | None, str | None, str | None]] | Exception) -> Any:
    async def read_sql_todos(*, timeout: float) -> Any:
        if isinstance(rows, Exception):
            raise rows
        return SimpleNamespace(
            rows=[SimpleNamespace(title=t, description=d, status=s) for t, d, s in rows]
        )

    plan = SimpleNamespace(read_sql_todos=read_sql_todos)
    return SimpleNamespace(rpc=SimpleNamespace(plan=plan))


async def test_copilots_to_do_table_becomes_the_sessions_list() -> None:
    session = _session(
        [
            ("Read", "the file", "done"),
            ("Write", None, "in_progress"),
            (None, "Test it", "blocked"),
            (None, None, "pending"),
        ]
    )
    report = await sdk_report(session, "SessionEventType.SESSION_TODOS_CHANGED", {})
    assert report == SessionReport(
        todos=[
            _shown("Read", "completed"),
            _shown("Write", "in_progress"),
            _shown("Test it", "pending"),
        ]
    )


async def test_a_list_too_long_for_the_server_is_cut_and_not_lost() -> None:
    session = _session([("\U0001f600" * 5000, None, "pending")] * 101)
    report = await sdk_report(session, "SESSION_TODOS_CHANGED", {})
    assert report is not None and report.todos is not None
    assert validate_session_todos(report.todos) == report.todos
    assert len(report.todos) == 100


@pytest.mark.parametrize(
    ("kind", "data", "expected"),
    [
        ("SESSION_TODOS_CHANGED", {}, None),  # the read fails
        (
            "SESSION_TITLE_CHANGED",
            {"title": "Fix the build"},
            SessionReport(title="Fix the build"),
        ),
        ("SESSION_TITLE_CHANGED", {"title": " "}, None),
        ("ASSISTANT_USAGE", {"title": "x"}, None),
        (
            "SESSION_WARNING",
            {"message": "No connectors.", "warningType": "mcp"},
            SessionReport(notice="GitHub Copilot warns: No connectors."),
        ),
        ("SESSION_WARNING", {"warningType": "mcp"}, None),
        (  # An address in a warning loses its sign-in and its query.
            "SESSION_WARNING",
            {"message": "No answer from https://me:s3cret@host.example/mcp?key=abc today."},
            SessionReport(
                notice="GitHub Copilot warns: No answer from https://host.example/mcp today."
            ),
        ),
        (  # A key that is in no address goes too.
            "SESSION_WARNING",
            {"message": "Not started: run --api-key sk-fixture0123456789 failed."},
            SessionReport(
                notice="GitHub Copilot warns: Not started: run --api-key [REDACTED] failed."
            ),
        ),
    ],
)
async def test_other_events_and_a_failed_read_report_nothing(
    kind: str, data: dict[str, Any], expected: SessionReport | None
) -> None:
    assert await sdk_report(_session(RuntimeError("gone")), kind, data) == expected


@pytest.mark.parametrize(
    ("update", "expected"),
    [
        (
            {
                "sessionUpdate": "plan",
                "entries": [
                    {"content": "Read", "priority": "high", "status": "completed"},
                    {"content": "Write", "priority": "low", "status": "in_progress"},
                    "not an entry",
                ],
            },
            [SessionReport(todos=[_shown("Read", "completed"), _shown("Write", "in_progress")])],
        ),
        ({"sessionUpdate": "plan", "entries": []}, [SessionReport(todos=[])]),
        ({"sessionUpdate": "plan"}, []),
        (
            {"sessionUpdate": "session_info_update", "title": "Fix it"},
            [SessionReport(title="Fix it")],
        ),
        ({"sessionUpdate": "session_info_update", "title": None}, []),
        ({"sessionUpdate": "session_info_update", "updatedAt": "2030-01-01T00:00:00Z"}, []),
    ],
)
def test_an_acp_agents_plan_and_title_leave_the_executor(
    update: dict[str, Any], expected: list[SessionReport]
) -> None:
    executor = AcpExecutor(AcpAgentConfig(command="some-agent"))
    assert executor._handle_session_update(update) == expected
    assert acp_report(update) == (expected[0] if expected else None)


async def test_a_title_that_copilot_writes_leaves_the_sdk_turn(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    script = [
        ("SESSION_TITLE_CHANGED", {"title": "Fix the build"}),
        ("ASSISTANT_MESSAGE", {"content": "Done."}),
    ]
    _install_fake_copilot(monkeypatch, turn_scripts=[script])
    executor = CopilotExecutor(github_token="fixture-token")
    turn = executor.run_turn([_user("hi")], [], "", ExecutorConfig(model="gpt-test"))
    events = [event async for event in turn]
    assert SessionReport(title="Fix the build") in events


def test_the_adapter_puts_a_report_on_the_runners_frame() -> None:
    sent: list[Any] = []
    adapter: Any = object.__new__(ExecutorAdapter)
    adapter._translate_event(
        SessionReport(title="Fix it", notice="Hm"), SimpleNamespace(emit=sent.append)
    )
    assert sent == [SessionReportFrame(title="Fix it", notice="Hm")]
    assert sent[0].type == SESSION_REPORT_FRAME


async def test_the_page_forgets_servers_whose_start_never_ended(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("omnigent._fork.copilot_session_report._STARTUP_ENDS_S", 0.05)
    seen: list[Any] = []

    def respond(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(202)

    failed = {"broken": {"status": "failed", "error": "no such program"}}
    servers = {**failed, "docs": {"status": "starting", "error": None}}
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(respond), base_url="http://server.invalid"
    ) as client:
        # The second report comes before the first one's end, and replaces it.
        for _ in range(2):
            await post_session_report(client, session_id="c", report={"mcp_startup": servers})
        async with asyncio.timeout(5):
            while len(seen) < 3:
                await asyncio.sleep(0.01)
        await asyncio.sleep(0.1)
    assert seen == [
        {"type": "external_mcp_startup", "data": {"servers": shown}}
        for shown in (servers, servers, failed)
    ]


async def test_a_report_goes_to_the_routes_that_hold_it_and_a_failure_stays_here() -> None:
    seen: list[tuple[str, Any]] = []

    def respond(request: httpx.Request) -> httpx.Response:
        seen.append((request.url.path, json.loads(request.content)))
        return httpx.Response(503)

    todos = [_shown("Read", "completed")]
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(respond), base_url="http://server.invalid"
    ) as client:
        await post_session_report(
            client, session_id="conv_1", report={"todos": todos, "title": "Fix\nthe build"}
        )
        await post_session_report(
            client, session_id="conv_1", report={"todos": [], "notice": "Hm"}
        )
    events = "/v1/sessions/conv_1/events"
    item = {"source": "execution", "code": WARNING_CODE, "message": "Hm", "level": "info"}
    note = {"item_type": "error", "item_data": item, "source_id": f"note:{WARNING_CODE}:Hm"}
    assert seen == [
        (events, {"type": "external_session_todos", "data": {"todos": todos}}),
        # Never the route of a rename by a person, which replaces a chosen title.
        ("/v1/sessions/conv_1/auto-title", {"title": "Fix the build"}),
        (events, {"type": "external_conversation_item", "data": note}),
        (events, {"type": "external_session_todos", "data": {"todos": []}}),
    ]
