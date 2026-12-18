"""Correlate Copilot SDK agent-scoped events with the spawning tool call."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from omnigent.inner.executor import SubAgentCompleted, SubAgentStarted
from omnigent.server.schemas import SubagentCompletedEvent


class ChildCompletion(SubagentCompletedEvent):
    """Runner-only completion frame; never sent to the server."""

    model: str | None = None
    reasoning_effort: str | None = None
    usage: dict[str, int | float] | None = None


@dataclass
class Child(SubAgentCompleted):
    model: str | None = None
    reasoning_effort: str | None = None
    counters: dict[str, int] = field(default_factory=dict)


def child_event(
    children: dict[str, Child], agent_id: str | None, kind: str, data: dict[str, Any]
) -> SubAgentStarted | Child | None:
    from omnigent.inner.copilot_executor import _accumulate_usage

    if kind.endswith("SUBAGENT_STARTED"):
        key = data["toolCallId"]
        children[agent_id or key] = Child(child_key=key, model=data.get("model"))
        return SubAgentStarted(
            child_key=key, title=data["agentDisplayName"], task=data.get("agentDescription", "")
        )
    if kind.endswith(("SUBAGENT_COMPLETED", "SUBAGENT_FAILED")):
        child = children.pop(agent_id or data["toolCallId"], None)
        if child is not None:
            child.ok = not (kind.endswith("SUBAGENT_FAILED") or data.get("cancelled"))
            child.summary = data.get("error", "")
            child.model = data.get("firstDispatchedModel") or data.get("model") or child.model
        return child
    if agent_id and kind.endswith(("ASSISTANT_USAGE", "SUBAGENT_CONFIGURED")):
        child = children[agent_id]
        child.model = data.get("model") or child.model
        child.reasoning_effort = data.get("reasoningEffort") or child.reasoning_effort
        if kind.endswith("ASSISTANT_USAGE"):
            _accumulate_usage(child.counters, data)
    return None
