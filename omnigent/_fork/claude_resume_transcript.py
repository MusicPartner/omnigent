"""Resume Claude from its own transcript when that file already holds the server history.

A cold resume rebuilds the local transcript from the session's Omnigent items. The
rebuilt file has no thinking blocks and shortened tool results, so the first turn
after a relaunch writes the whole conversation to the prompt cache again. When every
record the rebuild would write is already in the local file, on the branch Claude
resumes, and the file holds no turn the server lacks, the file is left untouched.
Records are matched by id. Any doubt keeps the rebuild.
"""

from __future__ import annotations

import functools
import json
import logging
from collections.abc import Awaitable, Callable, Iterable, Mapping
from contextvars import ContextVar
from pathlib import Path
from typing import TYPE_CHECKING, TypeAlias

from omnigent._fork.patches import Patch, register

if TYPE_CHECKING:
    from types import ModuleType

_logger = logging.getLogger(__name__)

_Record: TypeAlias = dict[str, object]

_CLAUDE_MAIN = "omnigent.harnesses.claude_native.main"
# The item types a rebuilt transcript carries.
_CONVERSATION_ITEM_TYPES = frozenset({"message", "function_call", "function_call_output"})
# Cost Claude restores may trail the server's by rounding, not by a turn.
_COST_TOLERANCE_USD = 0.01

# Set only around the rebuild of a plain resume; the record builder has other callers.
_may_keep: ContextVar[bool] = ContextVar("claude_resume_may_keep_local", default=False)


class _LocalTranscriptKept(Exception):
    """Leaves the rebuild before it writes, with the transcript to resume instead."""

    def __init__(self, target: Path, bridge_dir: Path, records: list[_Record]) -> None:
        super().__init__(str(target))
        self.target = target
        self.bridge_dir = bridge_dir
        self.records = records


def _read_complete_records(path: Path) -> list[tuple[int, _Record]] | None:
    """Return each record with its byte offset, or ``None`` if any line is incomplete."""
    try:
        data = path.read_bytes()
    except OSError:
        return None
    if not data.endswith(b"\n"):
        return None
    records: list[tuple[int, _Record]] = []
    offset = 0
    for line in data.split(b"\n"):
        if line.strip():
            try:
                record = json.loads(line)
            except ValueError:
                return None
            if not isinstance(record, dict):
                return None
            records.append((offset, record))
        offset += len(line) + 1
    return records


def _message(record: Mapping[str, object]) -> Mapping[str, object]:
    message = record.get("message")
    return message if isinstance(message, dict) else {}


def _is_compaction(record: Mapping[str, object]) -> bool:
    return record.get("isCompactSummary") is True or record.get("subtype") == "compact_boundary"


def _is_tool_result(record: Mapping[str, object]) -> bool:
    content = _message(record).get("content")
    return (
        record.get("type") == "user"
        and isinstance(content, list)
        and bool(content)
        and all(
            isinstance(block, dict) and block.get("type") == "tool_result" for block in content
        )
    )


def _active_uuids(records: Iterable[_Record], by_uuid: Mapping[str, _Record]) -> set[str]:
    """Return the records Claude resumes: the last turn's ancestors and their tool batches.

    Parallel tool calls share one ``message.id`` and each result hangs off its own call,
    so a batch is active as a whole. Empty when a parent is missing from the file.
    """
    chain: set[str] = set()
    leaf = None
    for record in records:
        if record.get("type") in ("user", "assistant") and record.get("uuid"):
            leaf = record.get("uuid")
    while leaf is not None:
        if not isinstance(leaf, str) or leaf in chain or leaf not in by_uuid:
            return set()
        chain.add(leaf)
        leaf = by_uuid[leaf].get("parentUuid")
    message_ids = {_message(by_uuid[uid]).get("id") for uid in chain} - {None}
    active = chain | {
        uid
        for uid, record in by_uuid.items()
        if record.get("type") == "assistant" and _message(record).get("id") in message_ids
    }
    return active | {
        uid
        for uid, record in by_uuid.items()
        if _is_tool_result(record) and record.get("parentUuid") in active
    }


def _snapshot_names(item: Mapping[str, object], summary_uuid: str) -> bool:
    """Whether a server compaction item was taken from this local compaction summary."""
    messages = item.get("compacted_messages")
    return any(
        isinstance(source_id, str) and source_id.startswith(f"{summary_uuid}:")
        for message in (messages if isinstance(messages, list) else [])
        if isinstance(message, dict)
        for source_id in message.get("forwarded_source_ids") or []
    )


def _same_rebuilt_record(local: _Record, rebuilt: _Record) -> bool:
    """Whether an earlier rebuild wrote what this one would, its write time aside."""
    return {**local, "timestamp": None} == {**rebuilt, "timestamp": None}


def covering_local_transcript(
    target: Path,
    *,
    session_id: str,
    items_by_uuid: Mapping[str, _Record],
    rebuilt: list[_Record],
) -> list[_Record] | None:
    """
    Return the local transcript's records when it can stand in for the rebuild.

    :param target: Claude's local ``<sid>.jsonl``.
    :param session_id: Omnigent conversation id, which forwarded item ids derive from.
    :param items_by_uuid: Committed server items by the uuid a rebuild gives each one.
    :param rebuilt: The records a rebuild would write, in order.
    :returns: The file's records, or ``None`` when it must be rebuilt.
    """
    from omnigent.entities.conversation import external_item_id
    from omnigent.harnesses.claude_native import PEER_MESSAGE_WAKE_KIND
    from omnigent.harnesses.claude_native.bridge import (
        _source_id,
        _transcript_items_from_entry,
        _transcript_source_key,
    )
    from omnigent.harnesses.claude_native.compaction_snapshot import preserved_compaction_snapshot

    read = _read_complete_records(target)
    if not read or not rebuilt:
        return None
    main = [(offset, record) for offset, record in read if record.get("isSidechain") is not True]
    by_uuid = {uid: record for _, record in main if isinstance(uid := record.get("uuid"), str)}
    active = _active_uuids((record for _, record in main), by_uuid)

    # Only what follows the last compaction is context; both sides must agree on which one.
    start = max((i + 1 for i, (_, record) in enumerate(main) if _is_compaction(record)), default=0)
    native_compaction = False
    if start:
        local_compaction = main[start - 1][1]
        compaction_uuid = str(local_compaction.get("uuid"))
        kept = {compaction_uuid}
        if compaction_uuid != rebuilt[0]["uuid"]:
            native_compaction = True
            server_compaction = items_by_uuid.get(str(rebuilt[0]["uuid"]), {})
            if not _snapshot_names(server_compaction, compaction_uuid):
                return None
            # Claude may chain the next turn onto the turns it kept instead of the summary.
            snapshot = preserved_compaction_snapshot(by_uuid, compaction_uuid)
            if snapshot is not None:
                kept = snapshot.covered
        if active.isdisjoint(kept):
            return None

    context = main[max(start - 1, 0) :]
    local_by_uuid = {
        uid: record for _, record in context if isinstance(uid := record.get("uuid"), str)
    }
    local_by_item_id: dict[str, _Record] = {}
    server_item_ids = {item.get("id") for item in items_by_uuid.values()}
    server_uuids = items_by_uuid.keys() | {record["uuid"] for record in rebuilt}
    for offset, record in context:
        _, forwarded = _transcript_items_from_entry(
            record,
            line_number=0,
            record_offset=offset,
            agent_name="claude-native-ui",
            current_response_id=None,
        )
        for item in forwarded:
            item_id = external_item_id(session_id, item.source_id)
            local_by_item_id[item_id] = record
            if (
                item.item_type in _CONVERSATION_ITEM_TYPES
                and not item.is_compact_summary
                and item_id not in server_item_ids
                and record.get("uuid") not in server_uuids
            ):
                return None
        # Turn markers the forwarder adds beside a record; Claude never sees them.
        for kind in ("scheduled_wake", PEER_MESSAGE_WAKE_KIND):
            marker = _source_id(_transcript_source_key(record, 0, offset), 0, kind)
            local_by_item_id[external_item_id(session_id, marker)] = record

    for record in rebuilt[1:] if native_compaction else rebuilt:
        uid = str(record["uuid"])
        if native_compaction and uid not in items_by_uuid:
            continue  # part of the snapshot taken from this file's own compaction
        local = local_by_uuid.get(uid)
        if local is not None:
            if not _same_rebuilt_record(local, record):
                return None
        elif uid in items_by_uuid:
            local = local_by_item_id.get(str(items_by_uuid[uid].get("id")))
        if local is None or local.get("uuid") not in active:
            return None
    return [record for _, record in read]


def _wrap_records(
    original: Callable[..., list[_Record]], module: ModuleType
) -> Callable[..., list[_Record]]:
    @functools.wraps(original)
    def build(
        items: list[_Record],
        *,
        session_id: str,
        external_session_id: str,
        cwd: Path,
        bridge_dir: Path,
        reference_boundary: str | None = None,
    ) -> list[_Record]:
        rebuilt = original(
            items,
            session_id=session_id,
            external_session_id=external_session_id,
            cwd=cwd,
            bridge_dir=bridge_dir,
            reference_boundary=reference_boundary,
        )
        if not _may_keep.get():
            return rebuilt
        target = module._claude_project_dir_for_cwd(cwd) / f"{external_session_id}.jsonl"
        try:
            local = covering_local_transcript(
                target,
                session_id=session_id,
                items_by_uuid={
                    module._synthetic_claude_transcript_uuid(
                        session_id=session_id,
                        external_session_id=external_session_id,
                        item=item,
                        index=index,
                    ): item
                    for index, item in enumerate(items)
                },
                rebuilt=rebuilt,
            )
        except Exception:  # An unexpected record shape must not cost the resume.
            _logger.warning(
                "Could not compare the local Claude transcript with the server history; "
                "rebuilding it: %s",
                target,
                exc_info=True,
                extra={"session_id": session_id},
            )
            return rebuilt
        if local is not None:
            raise _LocalTranscriptKept(target, bridge_dir, local)
        if target.exists():
            _logger.info(
                "Local Claude transcript does not match the server history; rebuilding it: %s",
                target,
                extra={"session_id": session_id},
            )
        return rebuilt

    return build


def _seed_resume_cost(kept: _LocalTranscriptKept, cost_usd: float) -> None:
    """Tell the forwarder which part of the session cost the kept file does not restore.

    Claude restores the file's last ``cost-state``. A killed Claude never wrote its own,
    so that record can be missing or older than the server's total.
    """
    from omnigent.harnesses.claude_native import bridge

    restored = 0.0
    for record in kept.records:
        if record.get("type") == "cost-state":
            total = record.get("totalCostUSD")
            restored = float(total) if isinstance(total, int | float) else 0.0
    missing = cost_usd - restored
    claude_session_id = kept.target.stem
    if missing <= _COST_TOLERANCE_USD and restored > 0:
        bridge.record_resume_cost_baseline(
            kept.bridge_dir, claude_session_id=claude_session_id, cost_usd=restored
        )
        return
    bridge.record_resume_cost_baseline(
        kept.bridge_dir, claude_session_id=claude_session_id, cost_usd=missing
    )
    bridge.write_resume_cost_baseline(
        kept.bridge_dir,
        bridge.ResumeCostBaseline(
            claude_session_id=claude_session_id, cost_usd=missing, restored=False
        ),
    )


def _wrap_ensure(
    original: Callable[..., Awaitable[Path | None]], _module: ModuleType
) -> Callable[..., Awaitable[Path | None]]:
    @functools.wraps(original)
    async def ensure(
        client: object,
        *,
        session_id: str,
        resume_copy: bool = False,
        resume_cost_usd: float | None = None,
        reference_boundary: str | None = None,
        **kwargs: object,
    ) -> Path | None:
        # A resume copy and a side chat's fenced history are always Omnigent's own files.
        # A sandboxed session can write to its own transcript folder, so that one is rebuilt.
        token = _may_keep.set(
            not resume_copy
            and reference_boundary is None
            and kwargs.get("transcript_project_dir") is None
        )
        try:
            return await original(
                client,
                session_id=session_id,
                resume_copy=resume_copy,
                resume_cost_usd=resume_cost_usd,
                reference_boundary=reference_boundary,
                **kwargs,
            )
        except _LocalTranscriptKept as kept:
            _logger.info(
                "Resuming Claude from its local transcript unchanged: %s",
                kept.target,
                extra={"session_id": session_id},
            )
            if resume_cost_usd is not None:
                try:
                    _seed_resume_cost(kept, resume_cost_usd)
                except (OSError, RuntimeError):
                    _logger.warning(
                        "Could not record the cold-resume cost for %r", session_id, exc_info=True
                    )
            return kept.target
        finally:
            _may_keep.reset(token)

    return ensure


register(
    Patch(
        _CLAUDE_MAIN,
        "_claude_transcript_records_from_session_items",
        _wrap_records,
        "d58f0828e03d9fe3",
        "keep a local Claude transcript that already covers the server history",
    )
)
register(
    Patch(
        _CLAUDE_MAIN,
        "_ensure_local_claude_resume_transcript",
        _wrap_ensure,
        "fb28b22493a522fb",
        "resume from the kept Claude transcript instead of a rebuilt one",
    )
)
