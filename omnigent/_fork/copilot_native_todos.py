"""Native Copilot: the agent's to-do list in the web, from the recorded calls of its ``sql`` tool.

Copilot keeps the list in a database of its own, which a second reader could keep it from
writing. The recording has each statement that ran, sub-agents' included, so the statements run
once more in a private database in memory. They can reach no file from there.
"""

from __future__ import annotations

import contextlib
import logging
import sqlite3
import time
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

import psutil

_logger = logging.getLogger(__name__)

_LOOK_S = 1.0
# After a post that failed, which can be refused each time.
_RETRY_S = 10.0
# For the statements of one call, which Copilot itself stops after a minute.
_QUERY_S = 1.0
# For all calls of a recording together.
_REPLAY_S = 10.0
_MAX_VALUE_BYTES = 100_000
# One match of a pattern is never interrupted, and takes value length times pattern length.
_MAX_PATTERN_BYTES = 1_000
_MAX_PAGES = 4096  # 16 MiB
# What one call may take beside its tables, for example to sort.
_MAX_WORK_BYTES = 64 << 20
_LOOK_AFTER_STEPS = 250
# The limit of pages does not count temporary tables, which stay in memory as well.
_DENIED = frozenset(
    {
        sqlite3.SQLITE_ATTACH,
        sqlite3.SQLITE_DETACH,
        sqlite3.SQLITE_PRAGMA,
        sqlite3.SQLITE_CREATE_TEMP_INDEX,
        sqlite3.SQLITE_CREATE_TEMP_TABLE,
        sqlite3.SQLITE_CREATE_TEMP_TRIGGER,
        sqlite3.SQLITE_CREATE_TEMP_VIEW,
    }
)
# As Copilot creates them in each session.
_TABLES = """
CREATE TABLE todos (
    id TEXT PRIMARY KEY, title TEXT NOT NULL, description TEXT,
    status TEXT DEFAULT 'pending' CHECK(status IN ('pending', 'in_progress', 'done', 'blocked')),
    created_at TEXT DEFAULT (datetime('now')), updated_at TEXT DEFAULT (datetime('now')));
CREATE TABLE todo_deps (
    todo_id TEXT NOT NULL, depends_on TEXT NOT NULL, PRIMARY KEY (todo_id, depends_on),
    FOREIGN KEY (todo_id) REFERENCES todos(id), FOREIGN KEY (depends_on) REFERENCES todos(id));
"""


def _judge(action: int, _a: object, _b: object, database: str | None, _trigger: object) -> int:
    # ``CREATE TABLE temp.x`` counts as the creation of an ordinary table.
    is_temporary = action == sqlite3.SQLITE_CREATE_TABLE and database == "temp"
    return sqlite3.SQLITE_DENY if is_temporary or action in _DENIED else sqlite3.SQLITE_OK


class RecordedTodos:
    """The to-do table after the ``sql`` calls that one recording has."""

    def __init__(self) -> None:
        self._database = sqlite3.connect(":memory:", isolation_level=None, check_same_thread=False)
        self._database.execute("PRAGMA temp_store = MEMORY")
        self._database.execute(f"PRAGMA max_page_count = {_MAX_PAGES}")
        self._database.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, _MAX_VALUE_BYTES)
        self._database.setlimit(sqlite3.SQLITE_LIMIT_LIKE_PATTERN_LENGTH, _MAX_PATTERN_BYTES)
        self._database.executescript(_TABLES)
        self._database.set_authorizer(self._may_prepare)
        self._process = psutil.Process()
        self._left_s = _REPLAY_S
        self._deadline = 0.0
        self._most_bytes = 0
        self._database.set_progress_handler(self._is_too_much, _LOOK_AFTER_STEPS)
        self._read_to = 0
        # The statements of calls without a result yet, and the calls that are applied.
        self._open: dict[str, str] = {}
        self._applied: set[str] = set()

    def read_on(self, recording: Path) -> bool:
        """Apply what *recording* has new; return whether any statement ran."""
        from omnigent._fork.copilot_native_state import _lines

        try:
            size = recording.stat().st_size
            if size == self._read_to:
                return False
            if size < self._read_to:
                # A withdrawn turn left the file. Copilot's table keeps what it did.
                self._read_to = 0
            before = len(self._applied)
            for end, _, record in _lines(recording, self._read_to, sub_agents=True):
                self._read_to = end
                if record is not None and isinstance(record.get("data"), dict):
                    self._take(record["type"], record["data"])
        except FileNotFoundError:
            return False
        return len(self._applied) > before

    def _take(self, kind: object, data: Mapping[str, Any]) -> None:
        call = data.get("toolCallId")
        if not isinstance(call, str) or call in self._applied:
            return
        if kind == "tool.execution_start" and data.get("toolName") == "sql":
            args = data.get("arguments")
            if not isinstance(args, dict):
                return
            query = args.get("query")
            # The other database is the history of all sessions, which is only read.
            if isinstance(query, str) and (args.get("database") or "session") == "session":
                self._open[call] = query
        elif kind == "tool.execution_complete":
            query = self._open.pop(call, None)
            if query is not None and data.get("success") is True:
                self._applied.add(call)
                self._run(query)

    def _may_prepare(self, action: int, *names: Any) -> int:
        # A short statement ends before the progress handler's first look.
        if time.monotonic() > self._deadline:
            return sqlite3.SQLITE_DENY
        return _judge(action, *names)

    def _is_too_much(self) -> bool:
        return (
            time.monotonic() > self._deadline or self._process.memory_info().rss > self._most_bytes
        )

    @contextlib.contextmanager
    def _limited(self) -> Iterator[None]:
        """Limit the time and memory of the statements that run inside."""
        began = time.monotonic()
        self._deadline = began + min(_QUERY_S, self._left_s)
        self._most_bytes = self._process.memory_info().rss + _MAX_WORK_BYTES
        try:
            yield
        finally:
            self._left_s -= time.monotonic() - began
            if self._left_s <= 0:
                _logger.warning("the to-do list stays as it is: its sql calls take too long")

    def _run(self, query: str) -> None:
        if self._left_s <= 0:
            return
        try:
            with self._limited():
                self._database.executescript(query)
        except (sqlite3.Error, ValueError) as error:
            _logger.info("a recorded sql call did not run again: %s", type(error).__name__)

    def rows(self) -> list[tuple[object, object]] | None:
        """Text and status of each to-do.

        ``None`` when the agent changed the table's form, or its calls no longer run here.
        """
        if self._left_s <= 0:
            return None
        try:
            with self._limited():
                return self._database.execute(
                    "SELECT coalesce(nullif(title, ''), description), status FROM todos"
                    " ORDER BY created_at, rowid"
                ).fetchall()
        except sqlite3.Error:
            return None


async def report_todos(module: Any, connection: Mapping[str, Any], recording: Path) -> None:
    """Show in the web the to-do list of the terminal's agent, now and whenever it changes.

    :param module: The forwarder.
    :param connection: What the mirror was started with.
    """
    import asyncio

    from omnigent._fork.copilot_session_report import TODOS_EVENT, _todos
    from omnigent._fork.held_posts import HeldClient
    from omnigent.cli_auth import open_server_client

    recorded = await asyncio.to_thread(RecordedTodos)
    shown: list[dict[str, str]] | None = None
    todos = shown
    while True:
        wait_s = _LOOK_S
        try:
            if await asyncio.to_thread(recorded.read_on, recording):
                rows = await asyncio.to_thread(recorded.rows)
                todos = shown if rows is None else _todos(rows)
            if todos != shown:
                async with open_server_client(
                    connection["base_url"],
                    headers=connection["headers"],
                    auth=connection.get("auth"),
                    timeout=module._POST_TIMEOUT_S,
                ) as client:
                    body = {"type": TODOS_EVENT, "data": {"todos": todos}}
                    url = f"/v1/sessions/{connection['session_id']}/events"
                    response = await HeldClient(client).post(url, json=body)
                    response.raise_for_status()
                    shown = todos
        except Exception:
            _logger.warning("copilot-native: could not report the to-do list", exc_info=True)
            wait_s = _RETRY_S
        await asyncio.sleep(wait_s)
