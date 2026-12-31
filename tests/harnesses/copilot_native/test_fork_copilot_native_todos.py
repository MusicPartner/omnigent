"""The to-do list of a Copilot terminal, from the sql calls in its recording."""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from typing import Any

import httpx
import pytest

from omnigent._fork import copilot_native_todos
from omnigent._fork.copilot_native_todos import RecordedTodos, report_todos
from omnigent.harnesses.copilot_native import forwarder
from tests._helpers.polling import poll_until_async

_ADD = (
    "INSERT INTO todos (id, title, description) VALUES ('a', 'Read', 'the file');"
    "INSERT INTO todos (id, title, description, status) VALUES ('b', '', 'Test it', 'blocked')"
)
_LISTED = [("Read", "pending"), ("Test it", "blocked")]


def _record(kind: str, data: dict[str, Any], agent: str | None = None) -> str:
    record = {"type": kind, "id": f"{kind}-{data['toolCallId']}", "data": data}
    return json.dumps({**record, **({"agentId": agent} if agent else {})}) + "\n"


def _call(
    call: str,
    query: Any,
    *,
    success: bool = True,
    agent: str | None = None,
    tool: str = "sql",
    **args: Any,
) -> str:
    arguments = {"query": query, "description": "x", **args}
    begun = {"toolCallId": call, "toolName": tool, "arguments": arguments}
    return _record("tool.execution_start", begun, agent) + _record(
        "tool.execution_complete", {"toolCallId": call, "success": success}, agent
    )


def _write(recording: Path, text: str) -> None:
    recording.write_text(text, encoding="utf-8", newline="")


@pytest.mark.parametrize(
    ("then", "rows"),
    [
        ("", _LISTED),
        (
            _call("2", "UPDATE todos SET status = 'done' WHERE id = 'a'"),
            [("Read", "done"), _LISTED[1]],
        ),
        (
            _call("2", "UPDATE todos SET status = 'in_progress' WHERE id = 'a'", agent="helper"),
            [("Read", "in_progress"), _LISTED[1]],
        ),
        (_call("2", "DELETE FROM todos", success=False), _LISTED),  # refused or failed
        (_call("2", "DELETE FROM todos", database="session_store"), _LISTED),
        (_call("2", "DELETE FROM todos", tool="other-sql"), _LISTED),
        (_call("2", 7) + _call("3", "not sql") + _call("4", "SELECT '\0'"), _LISTED),
        # The agent can fill the list from a table of its own.
        (
            _call("2", "CREATE TABLE plan (t)")
            + _call("3", "INSERT INTO plan VALUES ('Ship')")
            + _call("4", "DELETE FROM todos; INSERT INTO todos (id, title) SELECT t, t FROM plan"),
            [("Ship", "pending")],
        ),
        (_call("2", "DROP TABLE todos"), None),
    ],
)
def test_the_list_is_what_the_recorded_calls_made_of_it(
    tmp_path: Path, then: str, rows: list[tuple[str, str]] | None
) -> None:
    recording = tmp_path / "events.jsonl"
    _write(recording, _call("1", _ADD) + then)
    todos = RecordedTodos()
    assert todos.read_on(recording)
    assert todos.rows() == rows


@pytest.mark.parametrize(
    "query",
    [
        "ATTACH '{file}' AS other",
        "VACUUM INTO '{file}'",
        "PRAGMA max_page_count = 1000000000",
        "SELECT load_extension('{file}')",
        "WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM n) SELECT count(*) FROM n",
        "SELECT randomblob(900000000)",
        "CREATE TABLE big AS WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM n)"
        " SELECT randomblob(90000) FROM n",
        # Temporary tables count for no limit of pages.
        "CREATE TEMP TABLE big (x)",
        "CREATE TABLE temp.big (x)",
        "CREATE TEMP VIEW big AS SELECT 1",
        "CREATE TEMP TRIGGER big AFTER DELETE ON todos BEGIN SELECT 1; END",
        "CREATE VIRTUAL TABLE temp.big USING fts5(x)",
    ],
)
def test_a_recorded_statement_reaches_no_file_and_ends(
    tmp_path: Path, query: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(copilot_native_todos, "_QUERY_S", 0.2)
    caplog.set_level("INFO", copilot_native_todos.__name__)
    recording, file = tmp_path / "events.jsonl", tmp_path / "other.db"
    _write(recording, _call("1", _ADD) + _call("2", query.format(file=file.as_posix())))
    todos = RecordedTodos()
    todos.read_on(recording)
    assert "did not run again" in caplog.text
    assert todos.rows() == _LISTED
    assert not file.exists()


def test_a_recorded_statement_takes_no_memory_for_a_large_sort(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(copilot_native_todos, "_QUERY_S", 60.0)
    monkeypatch.setattr(copilot_native_todos, "_REPLAY_S", 60.0, raising=False)
    caplog.set_level("INFO", copilot_native_todos.__name__)
    recording = tmp_path / "events.jsonl"
    # Sorts 450 MB if nothing stops it, far past the 64 MB of growth that do. A sort little
    # over the limit can end unstopped when memory the process already holds is used again.
    sort = (
        "WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM n LIMIT 6000)"
        " SELECT count(*) FROM (SELECT randomblob(90000) AS b FROM n ORDER BY b LIMIT 5000)"
    )
    _write(recording, _call("1", _ADD) + _call("2", sort))
    todos = RecordedTodos()
    todos.read_on(recording)
    assert "did not run again" in caplog.text
    assert todos.rows() == _LISTED


@pytest.mark.parametrize(
    "query",
    [
        # One match of a long pattern takes seconds, and nothing interrupts it.
        pytest.param(
            "SELECT printf('%.*c', 99000, 'a') GLOB '*' || printf('%.*c', 30000, 'a') || 'b'",
            id="long-glob",
        ),
        pytest.param(
            "SELECT printf('%.*c', 99000, 'a') LIKE '%' || printf('%.*c', 30000, 'a') || 'b'",
            id="long-like",
        ),
        # A short statement ends before the first look at the time.
        pytest.param("SELECT length(randomblob(100001));" * 17_000, id="many-large-values"),
    ],
)
def test_a_recorded_call_is_not_left_to_run_for_long(
    tmp_path: Path, query: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(copilot_native_todos, "_QUERY_S", 0.2)
    caplog.set_level("INFO", copilot_native_todos.__name__)
    recording = tmp_path / "events.jsonl"
    _write(recording, _call("1", _ADD) + _call("2", query))
    todos = RecordedTodos()
    todos.read_on(recording)
    assert "did not run again" in caplog.text
    assert todos.rows() == _LISTED


def test_many_short_statements_of_one_call_share_its_limit_of_time(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("INFO", copilot_native_todos.__name__)
    recording = tmp_path / "events.jsonl"
    # Each ends before the progress handler's first look, and all together take seconds.
    _write(recording, _call("1", _ADD) + _call("2", "SELECT length(randomblob(99999));" * 17_000))
    todos = RecordedTodos()
    began = time.monotonic()
    todos.read_on(recording)
    assert time.monotonic() - began < copilot_native_todos._QUERY_S + 0.5
    assert "did not run again" in caplog.text
    assert todos.rows() == _LISTED


def test_all_calls_of_a_recording_share_one_limit_of_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(copilot_native_todos, "_QUERY_S", 0.2)
    monkeypatch.setattr(copilot_native_todos, "_REPLAY_S", 0.5, raising=False)
    recording = tmp_path / "events.jsonl"
    endless = (
        "WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM n) SELECT max(x) FROM n"
    )
    _write(recording, _call("1", _ADD) + "".join(_call(f"e{i}", endless) for i in range(20)))
    todos = RecordedTodos()
    began = time.monotonic()
    todos.read_on(recording)
    assert time.monotonic() - began < 2
    # The web keeps the list it shows.
    assert todos.rows() is None


def test_a_call_counts_once_also_after_a_withdrawn_turn(tmp_path: Path) -> None:
    recording = tmp_path / "events.jsonl"
    todos = RecordedTodos()
    assert not todos.read_on(recording)  # Copilot writes the file with the first message
    first = _call("1", "INSERT INTO todos (id, title) VALUES (hex(randomblob(4)), 'First')")
    begun, ended = _call("2", _ADD).splitlines(keepends=True)
    _write(recording, first + begun)
    assert todos.read_on(recording)
    assert not todos.read_on(recording)
    _write(recording, first + begun + ended)
    assert todos.read_on(recording)
    # Copilot takes the records out of the file, and leaves its table as it is.
    _write(recording, first)
    assert not todos.read_on(recording)
    assert todos.rows() == [("First", "pending"), *_LISTED]


async def test_the_web_gets_each_change_once_and_again_after_a_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent: list[Any] = []
    times: list[float] = []

    def answer(request: httpx.Request) -> httpx.Response:
        sent.append((request.url.path, json.loads(request.content)))
        times.append(time.monotonic())
        return httpx.Response(500 if len(sent) == 1 else 202, json={})

    monkeypatch.setattr(copilot_native_todos, "_LOOK_S", 0.005)
    monkeypatch.setattr(copilot_native_todos, "_RETRY_S", 0.3)
    monkeypatch.setattr(
        "omnigent.cli_auth.open_server_client",
        lambda base_url, **_: httpx.AsyncClient(
            base_url=base_url, transport=httpx.MockTransport(answer)
        ),
    )
    recording = tmp_path / "events.jsonl"
    connection = {"base_url": "http://server.invalid", "headers": {}, "session_id": "conv_1"}
    task = asyncio.create_task(report_todos(forwarder, connection, recording))
    try:
        _write(recording, _call("1", _ADD))
        await poll_until_async(lambda: len(sent) == 2)
        _write(recording, _call("1", _ADD) + _call("2", "DELETE FROM todos"))
        await poll_until_async(lambda: len(sent) == 3)
        await asyncio.sleep(0.05)
    finally:
        task.cancel()

    def event(*todos: tuple[str, str]) -> tuple[str, dict[str, Any]]:
        shown = [{"content": text, "status": s, "activeForm": text} for text, s in todos]
        return (
            "/v1/sessions/conv_1/events",
            {"type": "external_session_todos", "data": {"todos": shown}},
        )

    listed = event(("Read", "pending"), ("Test it", "pending"))
    assert sent == [listed, listed, event()]
    # A list that the server refuses is not sent with every look.
    assert times[1] - times[0] > 0.2
