"""A cold resume keeps Claude's local transcript when it already covers the server history."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import httpx
import pytest

from omnigent._fork import claude_resume_transcript as leaf
from omnigent.entities.conversation import external_item_id
from omnigent.harnesses.claude_native import bridge
from omnigent.harnesses.claude_native import main as claude_main
from tests._helpers.claude_compaction import claude_record, retained_compaction_transcript

_CLAUDE_ID = "a1b2c3d4-1234-5678-9abc-def012345670"
_SESSION = "conv_resume"
_Records = list[dict[str, Any]]


def _record(kind: str, uid: str, parent: str | None, content: Any, **extra: Any) -> dict[str, Any]:
    message_id = extra.pop("message_id", None)
    record = claude_record(
        kind, uid, parent, content, session_id=_CLAUDE_ID, message_id=message_id
    )
    return {**record, **extra}


def _call(uid: str, parent: str, call_id: str, message_id: str) -> dict[str, Any]:
    block = {"type": "tool_use", "id": call_id, "name": "Read", "input": {"file_path": "a.txt"}}
    return _record("assistant", uid, parent, [block], message_id=message_id)


def _result(uid: str, parent: str, call_id: str, content: Any) -> dict[str, Any]:
    block = {"type": "tool_result", "tool_use_id": call_id, "content": content}
    return _record("user", uid, parent, [block])


def _native_transcript() -> _Records:
    """One turn with thinking, a parallel tool batch and an image, as Claude Code writes it."""
    image = {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "A"}}
    return [
        {"type": "queue-operation", "operation": "enqueue", "sessionId": _CLAUDE_ID},
        _record("user", "prompt", None, [{"type": "text", "text": "Compare these"}, image]),
        {
            "type": "attachment",
            "uuid": "context",
            "parentUuid": "prompt",
            "attachment": {"type": "todo_reminder"},
        },
        _record(
            "assistant",
            "thought",
            "context",
            [{"type": "thinking", "thinking": "Read both files.", "signature": "c2ln"}],
            message_id="msg_1",
        ),
        _call("call-a", "thought", "toolu_a", "msg_1"),
        _call("call-b", "call-a", "toolu_b", "msg_1"),
        _result("result-a", "call-a", "toolu_a", "alpha"),
        _result("result-b", "call-b", "toolu_b", "beta"),
        _record("user", "sidechain", None, "sub-agent prompt", isSidechain=True),
        _record(
            "assistant",
            "answer",
            "result-b",
            [{"type": "text", "text": "They differ."}],
            message_id="msg_2",
        ),
        {"type": "last-prompt", "lastPrompt": "Compare these", "sessionId": _CLAUDE_ID},
    ]


def _turn(name: str, parent: str) -> _Records:
    return [
        _record("user", f"{name}-prompt", parent, f"{name} question"),
        _record(
            "assistant",
            f"{name}-answer",
            f"{name}-prompt",
            [{"type": "text", "text": f"{name} reply"}],
            message_id=f"msg_{name}",
        ),
    ]


def _dump(records: _Records) -> bytes:
    return "".join(json.dumps(record) + "\n" for record in records).encode()


class _Session:
    """A local transcript, the server items forwarded from it, and a cold resume over both."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.workspace = root / "repo"
        self.bridge_dir = bridge.bridge_dir_for_conversation_id(_SESSION)
        self.target = (
            claude_main._claude_project_dir_for_cwd(self.workspace) / f"{_CLAUDE_ID}.jsonl"
        )
        self.items: _Records = []

    def write(self, records: _Records) -> bytes:
        self.target.parent.mkdir(parents=True, exist_ok=True)
        self.target.write_bytes(_dump(records))
        return self.target.read_bytes()

    def forward(self, records: _Records) -> _Records:
        """The committed items the transcript forwarder posts for *records*."""
        path = self.root / "forwarded.jsonl"
        path.write_bytes(_dump(records))
        read = bridge.read_transcript_items_from_offset(path, 0, start_line=0, agent_name="agent")
        return [
            {
                "id": external_item_id(_SESSION, item.source_id),
                "response_id": item.response_id,
                "type": item.item_type,
                **item.data,
            }
            for item in read.items
            if not item.is_compact_summary
        ]

    async def resume(self, **options: Any) -> Path | None:
        def handler(request: httpx.Request) -> httpx.Response:
            assert request.url.path == f"/v1/sessions/{_SESSION}/items"
            return httpx.Response(200, json={"data": self.items, "has_more": False})

        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            return await claude_main._ensure_local_claude_resume_transcript(
                client,
                session_id=_SESSION,
                external_session_id=_CLAUDE_ID,
                workspace=self.workspace,
                bridge_dir=self.bridge_dir,
                **options,
            )

    async def assert_kept(self, expected: bytes, **options: Any) -> None:
        before = self.target.stat()
        assert await self.resume(**options) == self.target
        assert self.target.read_bytes() == expected
        after = self.target.stat()
        assert (after.st_ino, after.st_mtime_ns) == (before.st_ino, before.st_mtime_ns)
        assert [path.name for path in self.target.parent.iterdir()] == [self.target.name]

    async def assert_rebuilt(self, **options: Any) -> _Records:
        """The resume wrote exactly the records built from the server items."""
        assert await self.resume(**options) == self.target
        written = [json.loads(line) for line in self.target.read_bytes().splitlines()]
        expected = claude_main._claude_transcript_records_from_session_items(
            self.items,
            session_id=_SESSION,
            external_session_id=_CLAUDE_ID,
            cwd=self.workspace,
            bridge_dir=self.bridge_dir,
            reference_boundary=options.get("reference_boundary"),
        )
        assert [record["uuid"] for record in written if "uuid" in record] == [
            record["uuid"] for record in expected
        ]
        return written


@pytest.fixture
def session(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Session:
    monkeypatch.setattr(claude_main, "_CLAUDE_PROJECTS_DIR", tmp_path / "projects")
    monkeypatch.setattr(bridge, "_TRUSTED_PARENT", tmp_path)
    monkeypatch.setattr(bridge, "_BRIDGE_ROOT", tmp_path / "bridges")
    return _Session(tmp_path)


def _compaction_item(names: list[str], entries: _Records) -> dict[str, Any]:
    """The compaction item the forwarder posts: each entry names the record it came from."""
    return {
        "id": f"compaction-{names[0]}",
        "type": "compaction",
        "token_count": 0,
        "compacted_messages": [
            {"type": "message", **entry, "forwarded_source_ids": [f"{name}:0:message"]}
            for name, entry in zip(names, entries, strict=True)
        ],
    }


def _compacted_transcript(name: str = "summary") -> _Records:
    boundary = {
        "type": "system",
        "subtype": "compact_boundary",
        "uuid": f"{name}-boundary",
        "parentUuid": None,
        "compactMetadata": {"trigger": "auto"},
    }
    summary = _record(
        "user", name, f"{name}-boundary", "Earlier work, summarized", isCompactSummary=True
    )
    return [boundary, summary]


_SUMMARY_ENTRY = {"role": "user", "content": "Earlier work, summarized"}


@pytest.mark.asyncio
async def test_intact_transcript_is_resumed_byte_for_byte(session: _Session) -> None:
    records = [*_native_transcript(), *_turn("second", "answer")]
    original = session.write(records)
    session.items = session.forward(records)
    await session.assert_kept(original)


@pytest.mark.asyncio
async def test_tool_batch_that_finished_out_of_order_is_kept(session: _Session) -> None:
    records = _native_transcript()
    first, second = records[6:8]
    records[6:8] = [second, first]
    # The turn continues from the last result, which leaves the other call off that chain.
    records[-2]["parentUuid"] = first["uuid"]
    original = session.write(records)
    session.items = session.forward(records)
    await session.assert_kept(original)


@pytest.mark.asyncio
async def test_transcript_another_process_holds_open_is_kept(session: _Session) -> None:
    records = _native_transcript()
    original = session.write(records)
    session.items = session.forward(records)
    with session.target.open("ab"):
        await session.assert_kept(original)


@pytest.mark.asyncio
async def test_rebuilt_transcript_with_later_native_turns_is_kept(session: _Session) -> None:
    session.items = session.forward(_native_transcript())
    rebuilt = await session.assert_rebuilt()
    later = _turn("later", rebuilt[-1]["uuid"])
    with session.target.open("ab") as handle:
        handle.write(_dump(later))
    session.items += session.forward(later)
    await session.assert_kept(session.target.read_bytes())


@pytest.mark.asyncio
async def test_rebuilt_record_that_no_longer_matches_its_item_is_rebuilt(
    session: _Session,
) -> None:
    session.items = session.forward(_native_transcript())
    await session.assert_rebuilt()
    session.items[-1]["content"][0]["text"] = "Edited on the server"
    written = await session.assert_rebuilt()
    assert written[-1]["message"]["content"][0]["text"] == "Edited on the server"


@pytest.mark.asyncio
async def test_scheduled_wake_marker_does_not_force_a_rebuild(session: _Session) -> None:
    records = _native_transcript()
    original = session.write(records)
    session.items = session.forward(records)
    marker = {
        "id": external_item_id(_SESSION, "answer:0:scheduled_wake"),
        "type": "message",
        "role": "user",
        "content": [{"type": "input_text", "text": "[System: scheduled prompt fired]"}],
    }
    session.items.insert(-1, marker)
    await session.assert_kept(original)


@pytest.mark.asyncio
async def test_native_compaction_the_server_recorded_is_kept(session: _Session) -> None:
    before, after = _native_transcript(), _turn("after", "summary")
    original = session.write([*before, *_compacted_transcript(), *after])
    session.items = [
        *session.forward(before),
        _compaction_item(["summary"], [_SUMMARY_ENTRY]),
        *session.forward(after),
    ]
    await session.assert_kept(original)


@pytest.mark.asyncio
async def test_compaction_that_kept_recent_turns_is_kept(session: _Session) -> None:
    records = retained_compaction_transcript(session_id=_CLAUDE_ID)
    # Claude chains the next turn onto the last turn it kept, not onto the summary.
    after = _turn("after", "result")
    original = session.write([*records, *after])
    by_uuid = {record["uuid"]: record["message"] for record in records if "message" in record}
    names = ["summary", "request", "call", "result"]
    session.items = [
        *session.forward(records),
        _compaction_item(names, [by_uuid[name] for name in names]),
        *session.forward(after),
    ]
    await session.assert_kept(original)


@pytest.mark.asyncio
async def test_rebuilt_compaction_is_kept_on_the_next_resume(session: _Session) -> None:
    session.items = [
        *session.forward(_native_transcript()),
        _compaction_item(["summary"], [_SUMMARY_ENTRY]),
        *session.forward(_turn("after", "summary")),
    ]
    await session.assert_rebuilt()
    await session.assert_kept(session.target.read_bytes())


def _missing(session: _Session, records: _Records) -> None:
    session.target.unlink()


def _partial_last_line(session: _Session, records: _Records) -> None:
    session.target.write_bytes(session.target.read_bytes()[:-20])


def _unterminated_last_line(session: _Session, records: _Records) -> None:
    session.target.write_bytes(session.target.read_bytes().rstrip(b"\n"))


def _torn_middle_line(session: _Session, records: _Records) -> None:
    lines = session.target.read_bytes().splitlines(keepends=True)
    session.target.write_bytes(b"".join([*lines[:2], b'{"type":"us\n', *lines[2:]]))


def _missing_parent(session: _Session, records: _Records) -> None:
    session.write([record for record in records if record.get("uuid") != "context"])


def _empty(session: _Session, records: _Records) -> None:
    session.target.write_bytes(b"")


def _server_has_newer_items(session: _Session, records: _Records) -> None:
    session.items += session.forward(_turn("elsewhere", "answer"))


def _server_lacks_a_local_turn(session: _Session, records: _Records) -> None:
    session.write([*records, *_turn("unsent", "answer")])


def _server_rewound(session: _Session, records: _Records) -> None:
    del session.items[-2:]


def _server_forked(session: _Session, records: _Records) -> None:
    for index, item in enumerate(session.items):
        item["id"] = f"copied-{index}"


def _cleared(session: _Session, records: _Records) -> None:
    session.write(_turn("cleared", None))
    session.items += session.forward(_turn("cleared", None))


def _rewound_in_the_terminal(session: _Session, records: _Records) -> None:
    abandoned, retried = _turn("abandoned", "answer"), _turn("retried", "answer")
    session.write([*records, *abandoned, *retried])
    session.items += session.forward([*abandoned, *retried])


def _compacted_only_locally(session: _Session, records: _Records) -> None:
    session.write([*records, *_compacted_transcript()])


def _compacted_only_on_the_server(session: _Session, records: _Records) -> None:
    session.items.append(_compaction_item(["summary"], [_SUMMARY_ENTRY]))


def _compacted_again_locally(session: _Session, records: _Records) -> None:
    session.write([*records, *_compacted_transcript(), *_compacted_transcript("newer")])
    session.items.append(_compaction_item(["summary"], [_SUMMARY_ENTRY]))


def _rewound_past_the_compaction(session: _Session, records: _Records) -> None:
    after = _turn("after", "answer")
    session.write([*records, *_compacted_transcript(), *after])
    session.items += [
        _compaction_item(["summary"], [_SUMMARY_ENTRY]),
        *session.forward(after),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "diverge",
    [
        _missing,
        _partial_last_line,
        _unterminated_last_line,
        _torn_middle_line,
        _missing_parent,
        _empty,
        _server_has_newer_items,
        _server_lacks_a_local_turn,
        _server_rewound,
        _server_forked,
        _cleared,
        _rewound_in_the_terminal,
        _compacted_only_locally,
        _compacted_only_on_the_server,
        _compacted_again_locally,
        _rewound_past_the_compaction,
    ],
    ids=lambda diverge: diverge.__name__.strip("_"),
)
async def test_diverged_transcript_is_rebuilt(
    session: _Session, diverge: Callable[[_Session, _Records], None]
) -> None:
    records = _native_transcript()
    session.write(records)
    session.items = session.forward(records)
    diverge(session, records)
    await session.assert_rebuilt()


@pytest.mark.asyncio
@pytest.mark.parametrize("options", [{"resume_copy": True}, {"reference_boundary": "Reference"}])
async def test_copies_and_side_chats_are_always_rebuilt(
    session: _Session, options: dict[str, Any]
) -> None:
    records = _native_transcript()
    session.write(records)
    session.items = session.forward(records)
    await session.assert_rebuilt(**options)


@pytest.mark.asyncio
async def test_the_transcript_of_a_sandboxed_session_is_always_rebuilt(
    session: _Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    records = _native_transcript()
    session.write(records)
    session.items = session.forward(records)
    publish = Mock()
    monkeypatch.setattr(claude_main, "_publish_confined_resume_transcript", publish)

    await session.resume(transcript_project_dir=session.target.parent)

    publish.assert_called_once()


@pytest.mark.asyncio
async def test_unreadable_transcript_is_rebuilt(
    session: _Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    records = _native_transcript()
    session.write(records)
    session.items = session.forward(records)
    read_bytes = Path.read_bytes

    def locked(path: Path) -> bytes:
        if path == session.target:
            raise PermissionError(13, "The process cannot access the file")
        return read_bytes(path)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "read_bytes", locked)
        assert await session.resume() == session.target
    assert b"signature" not in session.target.read_bytes()


@pytest.mark.asyncio
async def test_a_failed_comparison_rebuilds_instead_of_failing_the_resume(
    session: _Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    records = _native_transcript()
    session.write(records)
    session.items = session.forward(records)

    def broken(*_args: object, **_kwargs: object) -> None:
        raise TypeError("unexpected record shape")

    monkeypatch.setattr(leaf, "covering_local_transcript", broken)
    await session.assert_rebuilt()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("file_cost", "server_cost", "baseline"),
    [
        (1.25, 1.25, (1.25, None)),  # Claude exited cleanly and restores all of it
        (1.0, 1.25, (0.25, False)),  # Claude was killed after an earlier clean exit
        (None, 1.25, (1.25, False)),  # Claude was killed and never wrote its cost
        (1.25, None, None),  # the server has no cost to restore
    ],
)
async def test_kept_transcript_accounts_for_the_cost_it_does_not_restore(
    session: _Session,
    file_cost: float | None,
    server_cost: float | None,
    baseline: tuple[float, bool | None] | None,
) -> None:
    records = _native_transcript()
    if file_cost is not None:
        records.append(claude_main._claude_cost_state_record(_CLAUDE_ID, file_cost))
    original = session.write(records)
    session.items = session.forward(records)
    await session.assert_kept(original, resume_cost_usd=server_cost)
    stored = bridge.read_resume_cost_baseline(session.bridge_dir)
    assert (stored and (stored.cost_usd, stored.restored)) == baseline
    assert stored is None or stored.claude_session_id == _CLAUDE_ID
