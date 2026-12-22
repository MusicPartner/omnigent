"""An agent's policies and label definitions cannot touch the project connection labels."""

from __future__ import annotations

import pytest

from omnigent._fork.project_connection_create import ROUTING_LABEL_KEYS
from omnigent.errors import OmnigentError
from omnigent.runtime.policies.builder import build_policy_engine
from omnigent.spec.types import AgentSpec, GuardrailsSpec, LabelDef
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore


@pytest.mark.parametrize("key", sorted(ROUTING_LABEL_KEYS))
def test_a_policy_write_leaves_the_connection_labels_alone(
    conversation_store: SqlAlchemyConversationStore, key: str
) -> None:
    session = conversation_store.create_conversation()
    conversation_store.set_labels(session.id, {key: "routed"})
    engine = build_policy_engine(
        spec=AgentSpec(spec_version=1),
        conversation_id=session.id,
        conversation_store=conversation_store,
    )

    with pytest.raises(OmnigentError, match="server-owned"):
        engine.apply_label_writes({"ordinary": "new", key: "x"})

    assert conversation_store.get_conversation(session.id).labels == {key: "routed"}
    engine.apply_label_writes({"ordinary": "new"})
    assert conversation_store.get_conversation(session.id).labels["ordinary"] == "new"


@pytest.mark.parametrize("key", sorted(ROUTING_LABEL_KEYS))
def test_an_agents_label_definitions_cannot_seed_the_connection_labels(
    conversation_store: SqlAlchemyConversationStore, key: str
) -> None:
    session = conversation_store.create_conversation()
    spec = AgentSpec(
        spec_version=1, guardrails=GuardrailsSpec(labels={key: LabelDef(initial="x")})
    )

    with pytest.raises(OmnigentError, match="server-owned"):
        build_policy_engine(
            spec=spec, conversation_id=session.id, conversation_store=conversation_store
        )

    assert key not in conversation_store.get_conversation(session.id).labels
