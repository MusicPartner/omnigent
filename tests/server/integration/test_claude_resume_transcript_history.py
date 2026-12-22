"""A Claude cold resume recognizes its transcript in the items the real server stored for it."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from omnigent.harnesses.claude_native import bridge
from omnigent.harnesses.claude_native import main as claude_main
from omnigent.harnesses.claude_native.forwarder import _post_external_conversation_item
from tests._helpers.claude_compaction import claude_record, retained_compaction_transcript
from tests.server.helpers import create_test_session

_CLAUDE_ID = "a1b2c3d4-1234-5678-9abc-def012345670"


@pytest.mark.asyncio
async def test_forwarded_and_compacted_history_keeps_the_local_transcript(
    client: httpx.AsyncClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(claude_main, "_CLAUDE_PROJECTS_DIR", tmp_path / "projects")
    monkeypatch.setattr(bridge, "_TRUSTED_PARENT", tmp_path)
    monkeypatch.setattr(bridge, "_BRIDGE_ROOT", tmp_path / "bridges")
    session = await create_test_session(
        client, labels={"omnigent.wrapper": "claude-code-native-ui"}
    )
    session_id = session["id"]
    workspace = tmp_path / "repo"
    target = claude_main._claude_project_dir_for_cwd(workspace) / f"{_CLAUDE_ID}.jsonl"
    target.parent.mkdir(parents=True)

    compacted = retained_compaction_transcript(session_id=_CLAUDE_ID)
    later = [
        claude_record("user", "ask", "result", "and now?", session_id=_CLAUDE_ID),
        claude_record(
            "assistant",
            "reply",
            "ask",
            [
                {"type": "thinking", "thinking": "Almost done.", "signature": "c2ln"},
                {"type": "text", "text": "Finished."},
            ],
            session_id=_CLAUDE_ID,
        ),
    ]
    records = [*compacted, *later]
    original = "".join(json.dumps(record) + "\n" for record in records).encode()
    target.write_bytes(original)
    messages = {record["uuid"]: record["message"] for record in compacted if "message" in record}

    read = bridge.read_transcript_items_from_offset(target, 0, start_line=0, agent_name="claude")
    for item in read.items:
        if not item.is_compact_summary:
            await _post_external_conversation_item(client, session_id=session_id, item=item)
            continue
        response = await client.post(
            f"/v1/sessions/{session_id}/events",
            json={
                "type": "compaction",
                "data": {
                    "summary": "summary of older context",
                    "last_item_id": "last",
                    "model": "unknown",
                    "token_count": 0,
                    "compacted_messages": [
                        {
                            "type": "message",
                            **messages[name],
                            "forwarded_source_ids": [f"{name}:0:message"],
                        }
                        for name in ("summary", "request", "call", "result")
                    ],
                },
            },
        )
        response.raise_for_status()

    async def resume() -> bytes:
        written = await claude_main._ensure_local_claude_resume_transcript(
            client,
            session_id=session_id,
            external_session_id=_CLAUDE_ID,
            workspace=workspace,
        )
        assert written == target
        return target.read_bytes()

    assert await resume() == original

    # A turn the file does not hold, e.g. from another machine, brings the rebuild back.
    response = await client.post(
        f"/v1/sessions/{session_id}/events",
        json={
            "type": "external_conversation_item",
            "data": {
                "item_type": "message",
                "item_data": {
                    "role": "user",
                    "content": [{"type": "input_text", "text": "from elsewhere"}],
                },
                "response_id": "resp_elsewhere",
                "source_id": "elsewhere:0:message",
            },
        },
    )
    response.raise_for_status()
    rebuilt = await resume()
    assert b"from elsewhere" in rebuilt
    assert b"Almost done." not in rebuilt
    assert await resume() == rebuilt
