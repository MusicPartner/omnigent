"""The Copilot mirror against a server that loses an answer, refuses an item or is away."""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest

from omnigent._fork import copilot_running_mode
from omnigent.harnesses.copilot_native import forwarder
from omnigent.runtime.tool_output import MAX_TOOL_OUTPUT_BYTES
from omnigent.session_event_batch import MAX_SESSION_EVENT_REQUEST_BYTES
from tests._helpers.polling import poll_until_async

_EVENTS = "external_conversation_item"


def _message(uuid: str, text: str) -> dict[str, Any]:
    return {"type": "user.message", "id": uuid, "data": {"content": text}}


class _Server:
    """Keeps items as the real one does: a ``source_id`` that it has is not stored again."""

    def __init__(self) -> None:
        self.items: list[dict[str, Any]] = []
        self.requests = 0
        # Answers a request for an item in place of the server; ``None`` lets it through.
        self.fault: Callable[[dict[str, Any]], httpx.Response | None] = lambda data: None
        self.loses_answer_of: set[str] = set()
        # The token totals it took, and the input total that it refuses with this status.
        self.totals: list[tuple[int, int, int]] = []
        self.refused_total = (0, 0)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        event = json.loads(request.content)
        if event["type"] == "external_session_usage":
            data = event["data"]
            total, status = self.refused_total
            if data["cumulative_input_tokens"] == total:
                return httpx.Response(status)
            kinds = ("input", "output", "cache_read_input")
            self.totals.append(tuple(data[f"cumulative_{kind}_tokens"] for kind in kinds))
        if event["type"] != _EVENTS:
            return httpx.Response(202, json={})
        self.requests += 1
        data = event["data"]
        if (refusal := self.fault(data)) is not None:
            return refusal
        source = data.get("source_id")
        if source is None or source not in [item.get("source_id") for item in self.items]:
            self.items.append(data)
        if source in self.loses_answer_of:
            self.loses_answer_of.remove(source)
            raise httpx.ReadTimeout("the answer was lost", request=request)
        return httpx.Response(202, json={})

    def texts(self) -> list[str]:
        """What a person reads, with ``!`` in front of a notice."""
        return [
            f"!{item['item_data']['message']}"
            if item["item_type"] == "error"
            else item["item_data"]["content"][0]["text"]
            for item in self.items
            if item["item_type"] != "function_call_output"
        ]


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch) -> _Server:
    from unittest.mock import AsyncMock

    server = _Server()
    monkeypatch.setattr(copilot_running_mode, "report_terminal", AsyncMock())
    monkeypatch.setattr(forwarder, "_SUPERVISOR_INITIAL_BACKOFF_S", 0.02)
    monkeypatch.setattr(
        "omnigent.cli_auth.open_server_client",
        lambda base_url, **_: httpx.AsyncClient(
            base_url=base_url, transport=httpx.MockTransport(server)
        ),
    )
    return server


async def _mirror(folder: Path, records: list[dict[str, Any]], until: Callable[[], bool]) -> None:
    """Run the mirror of a new chat while Copilot writes *records*."""
    events_file, bridge_dir = folder / "events.jsonl", folder / "bridge"
    task = asyncio.create_task(
        forwarder.forward_copilot_events_to_session(
            base_url="http://server.invalid",
            headers={},
            session_id="conv_1",
            bridge_dir=bridge_dir,
            agent_name="copilot",
            events_file=events_file,
            poll_interval_s=0.001,
        )
    )
    try:
        await poll_until_async((bridge_dir / forwarder._STATE_FILE).exists, interval_s=0.002)
        events_file.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
        await poll_until_async(until, timeout_s=20.0, interval_s=0.002)
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


_THREE = [_message("u-1", "one"), _message("u-2", "two"), _message("u-3", "three")]


async def test_a_lost_answer_shows_nothing_twice(tmp_path: Path, server: _Server) -> None:
    server.loses_answer_of = {"u-2"}

    await _mirror(tmp_path, _THREE, lambda: "three" in server.texts())

    assert server.texts() == ["one", "two", "three"]
    assert server.requests == 4


@pytest.mark.parametrize("status", [400, 404, 413])
async def test_a_refused_item_is_put_aside_and_the_chat_goes_on(
    tmp_path: Path, server: _Server, status: int
) -> None:
    server.fault = lambda data: httpx.Response(status) if data["source_id"] == "u-2" else None

    await _mirror(tmp_path, _THREE, lambda: "three" in server.texts())

    first, notice, last = server.texts()
    assert (first, last) == ("one", "three")
    assert notice.startswith("!") and str(status) in notice
    [kept] = (tmp_path / "bridge" / "dead_letter.jsonl").read_text("utf-8").splitlines()
    kept = json.loads(kept)
    assert (kept["session_id"], kept["http_status"]) == ("conv_1", status)
    assert kept["payload"]["item_data"]["content"][0]["text"] == "two"
    # Three tries as in Claude Code, one for each other item and one for the notice.
    assert server.requests == 3 + 2 + 1


async def test_a_short_sign_in_fault_loses_nothing(tmp_path: Path, server: _Server) -> None:
    server.fault = lambda data: httpx.Response(401) if server.requests <= 4 else None

    await _mirror(tmp_path, _THREE, lambda: "three" in server.texts())

    assert server.texts() == ["one", "two", "three"]
    assert not (tmp_path / "bridge" / "dead_letter.jsonl").exists()


@pytest.mark.parametrize("notice_stored", [True, False])
async def test_a_missing_item_is_done_when_the_chat_says_so_or_never_can(
    tmp_path: Path, server: _Server, notice_stored: bool
) -> None:
    notices = 0

    def fault(data: dict[str, Any]) -> httpx.Response | None:
        nonlocal notices
        if data["source_id"] == "u-2":
            return httpx.Response(400)
        if data["item_type"] != "error":
            return None
        notices += 1
        if notices == 1:
            return httpx.Response(503)
        return None if notice_stored else httpx.Response(400)

    server.fault = fault
    await _mirror(tmp_path, _THREE, lambda: "three" in server.texts())

    assert [text[0] for text in server.texts()] == (
        ["o", "!", "t"] if notice_stored else ["o", "t"]
    )
    assert notices == (2 if notice_stored else 1 + 3)
    kept = (tmp_path / "bridge" / "dead_letter.jsonl").read_text("utf-8").splitlines()
    assert len(kept) == 1


@pytest.mark.parametrize("status", [400, 401])
async def test_the_next_cost_report_makes_up_for_a_refused_one(
    tmp_path: Path, server: _Server, status: int
) -> None:
    server.refused_total = (1000, status)

    def usage(uuid: str, *counts: int) -> dict[str, Any]:
        names = ("inputTokens", "outputTokens", "cacheReadTokens")
        data = {"usage": dict(zip(names, counts, strict=True))}
        return {"type": "session.usage_record", "id": uuid, "data": data}

    records = [usage("c-1", 1000, 5, 900), usage("c-2", 10, 1, 0)]
    await _mirror(tmp_path, records, lambda: bool(server.totals))

    assert server.totals == [(1010, 6, 900)]


async def test_a_server_that_is_away_is_asked_less_and_less(
    tmp_path: Path, server: _Server, caplog: pytest.LogCaptureFixture
) -> None:
    server.fault = lambda data: httpx.Response(503) if server.requests <= 5 else None

    await _mirror(tmp_path, _THREE, lambda: "three" in server.texts())

    assert server.texts() == ["one", "two", "three"]
    assert server.requests == 5 + 3
    away = [record for record in caplog.records if "posting again" in record.getMessage()]
    assert len(away) == 5 and not any(record.exc_info for record in away)


async def test_a_huge_tool_output_is_cut_and_a_huge_message_is_put_aside(
    tmp_path: Path, server: _Server
) -> None:
    # The server closes the upload of such a request, which looks like a broken connection.
    huge = "x" * (MAX_SESSION_EVENT_REQUEST_BYTES + 1)
    output = {
        "type": "tool.execution_complete",
        "id": "t-1",
        "data": {"toolCallId": "call-1", "success": True, "result": {"content": huge}},
    }

    records = [output, _message("u-1", huge), _message("u-2", "after")]
    await _mirror(tmp_path, records, lambda: "after" in server.texts())

    cut = server.items[0]["item_data"]["output"]
    assert cut.startswith("xxx") and len(cut) < MAX_TOOL_OUTPUT_BYTES + 200
    notice, last = server.texts()
    assert notice.startswith("!") and last == "after"
