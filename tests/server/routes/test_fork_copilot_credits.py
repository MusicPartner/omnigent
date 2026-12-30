"""A Copilot session costs what Copilot billed, which covers its own sub-agents."""

from __future__ import annotations

from typing import Any

import pytest

from omnigent._wrapper_labels import ACP_SUBAGENT_ID_LABEL_KEY
from omnigent.llms.context_window import ModelPricing
from omnigent.runtime.policies.builder import (
    _policy_usage_seed,
    load_session_usage,
    load_session_usage_and_tree_usage,
)
from omnigent.server.routes._sessions.orchestration import (
    _agent_costs,
    _persist_native_cumulative_usage,
)
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore

_AGENT_ID = "0123456789abcdef0123456789abcdef"
_PRICE = 0.01


def _tokens(count: int) -> dict[str, Any]:
    return {"cumulative_input_tokens": count, "model": "priced"}


def _bill(usd: float) -> dict[str, Any]:
    return {"cumulative_cost_usd": usd, "cost_covers_subagents": True}


@pytest.mark.parametrize(
    ("own_tokens", "own_agent_tokens", "bill", "limit"),
    [
        pytest.param(10, 40, 0.50, 0.50, id="as-estimated"),
        pytest.param(10, 40, 0.30, 0.50, id="less-than-estimated"),
        pytest.param(10, 40, 0.80, 0.80, id="more-than-estimated"),
        pytest.param(10, 40, 0.20, 0.50, id="less-than-the-sub-agents-estimate"),
    ],
)
def test_the_bill_is_shown_once_and_never_lowers_a_limit(
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
    own_tokens: int,
    own_agent_tokens: int,
    bill: float,
    limit: float,
) -> None:
    monkeypatch.setattr(
        "omnigent.llms.context_window.fetch_model_pricing_with_provider",
        lambda *_a, **_kw: ModelPricing(input_per_token=_PRICE, output_per_token=0),
    )
    store = SqlAlchemyConversationStore(db_uri)
    parent = store.create_conversation(title="copilot", agent_id=_AGENT_ID).id

    def child(tokens: int, labels: dict[str, str]) -> str:
        made = store.create_conversation(
            title=f"child of {tokens}",
            kind="sub_agent",
            parent_conversation_id=parent,
            agent_id=_AGENT_ID,
        ).id
        store.set_labels(made, labels)
        _persist_native_cumulative_usage(made, _tokens(tokens), store)
        return made

    inside = child(own_agent_tokens, {ACP_SUBAGENT_ID_LABEL_KEY: "a1"})
    # A session that Omnigent started for this one is not on Copilot's bill for it.
    other = child(100, {})
    _persist_native_cumulative_usage(parent, _tokens(own_tokens), store)

    for _twice in range(2):
        _persist_native_cumulative_usage(parent, _bill(bill), store)
        usage, tree = load_session_usage_and_tree_usage(parent, store)
        assert usage["total_cost_usd"] == pytest.approx(bill + 1)
        # Estimates above the bill are left out of the models' costs, their tokens are not.
        model = usage["by_model"]["priced"]
        assert model["input_tokens"] == own_tokens + own_agent_tokens + 100
        assert model.get("total_cost_usd") == (None if bill < 0.50 else pytest.approx(1.50))
        costs = {cost.id: cost.cost_usd for cost in _agent_costs(tree, parent)}
        assert costs[parent] == pytest.approx(bill + 1)
        assert (costs[inside], costs[other]) == (pytest.approx(0.40), pytest.approx(1))
        # What a cost limit reads.
        assert _policy_usage_seed(parent, store)["total_cost_usd"] == pytest.approx(limit + 1)

    # Until the next bill the server adds its estimate of what came after the last one.
    before = store.get_conversation(parent).session_usage["total_cost_usd"]
    more = round(before / _PRICE) + 5
    _persist_native_cumulative_usage(parent, _tokens(more), store)
    assert load_session_usage(parent, store)["total_cost_usd"] == pytest.approx(bill + 1.05)


def test_a_report_without_the_mark_is_left_to_the_server(db_uri: str) -> None:
    store = SqlAlchemyConversationStore(db_uri)
    session = store.create_conversation(title="other", agent_id=_AGENT_ID).id
    for cost in (0.50, 0.30):
        _persist_native_cumulative_usage(session, {"cumulative_cost_usd": cost}, store)
    assert load_session_usage(session, store)["total_cost_usd"] == pytest.approx(0.50)
