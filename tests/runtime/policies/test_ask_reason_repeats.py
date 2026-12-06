"""A reason several ASKing policies share is shown once in the combined approval."""

from __future__ import annotations

import pytest

from omnigent.policies.types import EvaluationContext, PolicyAction
from omnigent.runtime.policies.engine import PolicyEngine
from omnigent.spec.types import Phase, PhaseSelector
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from tests.runtime.policies.conftest import make_fixed_policy


def _ask(name: str, reason: str):  # type: ignore[no-untyped-def]
    return make_fixed_policy(
        name=name,
        on=[PhaseSelector(phase=Phase.TOOL_CALL, tool_name="run_shell")],
        action=PolicyAction.ASK,
        reason=reason,
    )


@pytest.mark.asyncio
async def test_shared_ask_reason_is_shown_once(
    conversation_store: SqlAlchemyConversationStore,
) -> None:
    engine = PolicyEngine(
        policies=[_ask("a", "check failed"), _ask("b", "check failed"), _ask("c", "other")],
        label_defs={},
        ask_timeout=30,
        conversation_id=conversation_store.create_conversation().id,
        initial_labels={},
        conversation_store=conversation_store,
    )
    result = await engine.evaluate(
        EvaluationContext(
            phase=Phase.TOOL_CALL,
            content={"name": "run_shell", "arguments": {}},
            tool_name="run_shell",
        )
    )
    assert result.action == PolicyAction.ASK
    assert result.reason == "a: check failed; b: (same reason); c: other"
    assert result.deciding_policies == ["a", "b", "c"]
