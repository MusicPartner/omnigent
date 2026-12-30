"""Show what Copilot billed for a session in place of the server's estimates.

Copilot's total covers its own sub-agents, whose tokens the server has priced on their child
sessions. So the parent is charged for the rest only, and where the estimates come to more than
the bill, a correction lowers what is shown. Cost limits and the daily totals do not read the
correction: there a report can still only raise the cost.
"""

from __future__ import annotations

import functools
from collections.abc import Callable, Sequence
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from omnigent._fork.patches import Patch, register

if TYPE_CHECKING:
    from types import ModuleType

    from omnigent.stores.conversation_store import ConversationStore, SpawnTreeUsage

_ORCHESTRATION = "omnigent.server.routes._sessions.orchestration"
# In ``session_usage``: what to add to the costs of the session and its sub-agents, never above 0.
_CORRECTION = "billed_correction_usd"


def _subagents_cost(store: ConversationStore, session_id: str) -> float:
    """What the server has priced for the sub-agents that run inside the session's own agent."""
    from omnigent._wrapper_labels import ACP_SUBAGENT_ID_LABEL_KEY

    cost, after = 0.0, None
    while True:
        page = store.list_conversations(
            limit=100,
            after=after,
            kind="sub_agent",
            parent_conversation_id=session_id,
            include_archived=True,
        )
        for child in page.data:
            if child.labels.get(ACP_SUBAGENT_ID_LABEL_KEY):
                cost += (child.session_usage or {}).get("total_cost_usd") or 0.0
        if not page.has_more or page.last_id is None:
            return cost
        after = page.last_id


def _charge_the_rest(original: Callable[..., Any], module: ModuleType) -> Callable[..., Any]:
    @functools.wraps(original)
    def persist(session_id: str, data: dict[str, Any], store: ConversationStore) -> float | None:
        billed = None
        if data.get("cost_covers_subagents") is True:
            billed = module._coerce_cumulative_field(data, "cumulative_cost_usd", numeric=True)
        if billed is None:
            return original(session_id, data, store)
        own = billed - _subagents_cost(store, session_id)
        shown = original(session_id, {**data, "cumulative_cost_usd": max(0.0, own)}, store)
        if (conversation := store.get_conversation(session_id)) is not None:
            usage = dict(conversation.session_usage or {})
            usage[_CORRECTION] = own - usage["total_cost_usd"]
            store.set_session_usage(session_id, usage)
        return shown

    return persist


def _show_the_bill(original: Callable[..., Any], module: ModuleType) -> Callable[..., Any]:
    @functools.wraps(original)
    def total(tree: Sequence[SpawnTreeUsage], conversation_id: str) -> dict[str, Any]:
        totals = original(tree, conversation_id)
        corrections = {row.id: row.session_usage.get(_CORRECTION) or 0.0 for row in tree}
        # A limit reads ``policy_cost_usd``, which the original has summed by now.
        if any(corrections.values()) and "total_cost_usd" in totals:
            members = module._subtree_conversation_ids(tree, conversation_id)
            totals["total_cost_usd"] += sum(corrections[member] for member in members)
            # The bill names no model: where the estimates are higher, models show tokens only.
            models = totals.get("by_model", {}).values()
            estimated = sum(model.get("total_cost_usd", 0.0) for model in models)
            if estimated > totals["total_cost_usd"] + 1e-9:
                for model in models:
                    model.pop("total_cost_usd", None)
        return totals

    return total


def _show_the_bill_by_agent(
    original: Callable[..., Any], _module: ModuleType
) -> Callable[..., Any]:
    def corrected(row: SpawnTreeUsage) -> SpawnTreeUsage:
        usage = row.session_usage
        if not (correction := usage.get(_CORRECTION)):
            return row
        cost = usage["total_cost_usd"] + correction
        return replace(row, session_usage={**usage, "total_cost_usd": cost})

    @functools.wraps(original)
    def agent_costs(tree: Sequence[SpawnTreeUsage], session_id: str) -> Any:
        return original([corrected(row) for row in tree], session_id)

    return agent_costs


for _patch in (
    Patch(
        _ORCHESTRATION,
        "_persist_native_cumulative_usage",
        _charge_the_rest,
        "7016f85d00d3bc53",
        "do not count the sub-agents in Copilot's bill twice",
    ),
    Patch(
        "omnigent.runtime.policies.builder",
        "_sum_subtree_usage",
        _show_the_bill,
        "fe7fc1d97b802abe",
        "show a Copilot session's cost as Copilot billed it",
    ),
    Patch(
        _ORCHESTRATION,
        "_agent_costs",
        _show_the_bill_by_agent,
        "ddd0121e064cf493",
        "show each agent's cost so that they add up to Copilot's bill",
        layer=1,
    ),
):
    register(_patch)
