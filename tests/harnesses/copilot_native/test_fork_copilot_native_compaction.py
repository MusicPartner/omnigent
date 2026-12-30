"""A compaction of the Copilot terminal leaves its line in the chat, as Claude Code's does."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from omnigent._fork import patches
from omnigent.harnesses.copilot_native import forwarder


def _record(data: dict[str, Any], **fields: Any) -> str:
    event = {"type": "session.compaction_complete", "id": "c1", "data": data, **fields}
    return json.dumps(event) + "\n"


_KEPT = {"success": True, "summaryContent": " What was done. "}
_PLACEHOLDER = "[GitHub Copilot compaction — context was compacted in the terminal]"


@pytest.mark.parametrize(
    ("record", "kept"),
    [
        (_record(_KEPT), "What was done."),
        (_record({"success": True}), _PLACEHOLDER),
        (_record({"success": False, "summaryContent": "half"}), None),
        # A sub-agent compacts its own history, not the chat's.
        (_record(_KEPT, agentId="a1"), None),
    ],
)
async def test_a_compaction_is_recorded_once(
    record: str, kept: str | None, tmp_path: Path
) -> None:
    events = tmp_path / "events.jsonl"
    events.write_text(record, encoding="utf-8")
    patches.install()
    items: list[dict[str, Any]] = []

    def answer(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            assert dict(request.url.params) == {"limit": "1", "order": "desc"}
            return httpx.Response(200, json={"data": [{"id": "msg_9"}]})
        body = json.loads(request.content)
        if body["type"] == "compaction":
            items.append(body["data"])
        return httpx.Response(202)

    state = forwarder._ForwardState()
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(answer), base_url="http://server"
    ) as client:
        # The second time, the mirror starts anew with what the first one kept.
        for _ in range(2):
            actions, _, _ = forwarder._read_new_forward_events(
                events, 0, state.seen_uuids or [], "copilot", ""
            )
            await forwarder._deliver_forward_actions(
                client,
                session_id="conv_1",
                bridge_dir=tmp_path,
                state=state,
                actions=actions,
            )

    expected = {"summary": kept, "last_item_id": "msg_9", "model": "unknown", "token_count": 0}
    assert items == ([expected] if kept else [])


@pytest.mark.parametrize("answer", [httpx.Response(503), httpx.Response(200)])
async def test_a_server_that_does_not_give_its_items_stops_no_mirror(
    answer: httpx.Response, tmp_path: Path
) -> None:
    events = tmp_path / "events.jsonl"
    events.write_text(_record(_KEPT), encoding="utf-8")
    patches.install()
    state = forwarder._ForwardState()

    def server(request: httpx.Request) -> httpx.Response:
        return answer if request.method == "GET" else httpx.Response(202)

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(server), base_url="http://server"
    ) as client:
        actions, _, _ = forwarder._read_new_forward_events(events, 0, [], "copilot", "")
        await forwarder._deliver_forward_actions(
            client, session_id="conv_1", bridge_dir=tmp_path, state=state, actions=actions
        )

    assert state.seen_uuids == ["c1"]
