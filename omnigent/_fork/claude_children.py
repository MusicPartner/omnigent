"""Record on a Claude sub-agent's child session the effort and tokens its transcript shows.

Claude bills every sub-agent in the parent session's total, so a child reports its tokens
at no cost. Without that zero the server would price them and count the spend twice.
"""

from __future__ import annotations

import functools
import json
import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, TypeAlias

from omnigent._fork.patches import Patch, register

if TYPE_CHECKING:
    from types import ModuleType

    import httpx

    from omnigent.harnesses.claude_native.bridge import TranscriptReadResult
    from omnigent.harnesses.claude_native.forwarder import SubagentEntry, _PostRetryTracker
    from omnigent.server.schemas import AgentCost
    from omnigent.stores.conversation_store import SpawnTreeUsage

    _AgentCosts: TypeAlias = Callable[[Sequence[SpawnTreeUsage], str], list[AgentCost]]

_logger = logging.getLogger(__name__)

ChildUsage: TypeAlias = dict[str, str | int | float]


def _read_child(transcript_path: Path, root: Path | None) -> tuple[str | None, ChildUsage | None]:
    """The latest effort and the running token use, each message counted once."""
    from omnigent.harnesses.claude_native.bridge import (
        _model_from_transcript_entry,
        _read_complete_jsonl_records,
        _usage_from_transcript_entry,
    )
    from omnigent.util.reasoning_effort import CLAUDE_EFFORTS

    effort = model = None
    # Claude writes one record per content block and repeats the message's usage in each.
    by_message: dict[object, dict[str, int]] = {}
    read = _read_complete_jsonl_records(
        transcript_path, byte_offset=0, start_line=0, transcript_root=root
    )
    for index, record in enumerate(read.records):
        try:
            entry = json.loads(record.text or "")
        except json.JSONDecodeError:
            continue
        if not isinstance(entry, dict) or (used := _model_from_transcript_entry(entry)) is None:
            continue
        model = used
        if entry.get("effort") in CLAUDE_EFFORTS:
            effort = entry["effort"]
        if usage := _usage_from_transcript_entry(entry):
            by_message[entry["message"].get("id") or entry.get("requestId") or index] = usage
    if model is None or not by_message:
        return effort, None

    def total(key: str) -> int:
        return sum(usage.get(key, 0) for usage in by_message.values())

    return effort, {
        "model": model,
        # The server's input total includes cache reads and has no field for cache writes.
        "cumulative_input_tokens": total("context_tokens"),
        "cumulative_cache_read_input_tokens": total("cache_read_input_tokens"),
        "cumulative_output_tokens": total("output_tokens"),
        "cumulative_cost_usd": 0.0,
    }


async def observe_child(
    entry: SubagentEntry,
    result: TranscriptReadResult,
    transcript_path: Path,
    transcript_root: Path | None,
) -> SubagentEntry:
    """*entry* with the child's effort and usage, reread only after a new assistant record."""
    import asyncio

    if result.latest_model is None:
        return entry
    effort, usage = await asyncio.to_thread(_read_child, transcript_path, transcript_root)
    return replace(
        entry,
        observed_effort=effort or entry.observed_effort,
        observed_usage=usage or entry.observed_usage,
    )


async def report_child(
    client: httpx.AsyncClient, entry: SubagentEntry, retry_tracker: _PostRetryTracker
) -> SubagentEntry:
    """Post what the child session does not have yet; *entry* itself when nothing was posted."""
    # Every start of a hook or the CLI loads this module, and httpx is slow to load.
    import httpx

    from omnigent.util.http_retry import wait_out_rate_limits

    effort, usage = entry.observed_effort, entry.observed_usage

    async def post(kind: str, data: Mapping[str, object]) -> bool:
        """Whether *data* needs no further attempt: delivered, or rejected for good."""
        child_id = entry.child_conversation_id
        retry_key = f"subagent_report:{child_id}:{kind}"
        if retry_tracker.retry_delay_s(retry_key) is not None:
            return False
        try:
            response = await wait_out_rate_limits(
                lambda: client.post(
                    f"/v1/sessions/{child_id}/events", json={"type": kind, "data": data}
                )
            )
            response.raise_for_status()
        except httpx.HTTPError as exc:
            _logger.warning("Failed to post %s for child %s", kind, child_id, exc_info=True)
            return retry_tracker.record_failure(
                retry_key, exc, session_id=child_id, give_up_after_budget=False
            ).exhausted
        retry_tracker.clear(retry_key)
        return True

    if effort != entry.posted_effort and await post(
        "external_reasoning_effort_change", {"reasoning_effort": effort}
    ):
        entry = replace(entry, posted_effort=effort)
    if (
        usage is not None
        and usage != entry.posted_usage
        and await post("external_session_usage", usage)
    ):
        entry = replace(entry, posted_usage=usage)
    return entry


def _keep_estimates(original: _AgentCosts, _module: ModuleType) -> _AgentCosts:
    @functools.wraps(original)
    def agent_costs(tree: Sequence[SpawnTreeUsage], session_id: str) -> list[AgentCost]:
        """Show the parent's estimate for a child that reports its tokens at no cost."""
        estimated = {
            child_id
            for row in tree
            for child_id in row.session_usage.get("subagent_costs_usd") or ()
        }

        def unpriced(row: SpawnTreeUsage) -> SpawnTreeUsage:
            if row.id not in estimated or row.session_usage.get("total_cost_usd") != 0:
                return row
            usage = {k: v for k, v in row.session_usage.items() if k != "total_cost_usd"}
            return replace(row, session_usage=usage)

        return original([unpriced(row) for row in tree], session_id)

    return agent_costs


register(
    Patch(
        "omnigent.server.routes._sessions.orchestration",
        "_agent_costs",
        _keep_estimates,
        "ddd0121e064cf493",
        "show the estimated cost of a Claude sub-agent whose spend its parent carries",
    )
)
