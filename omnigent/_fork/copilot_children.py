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


class ChildEvents:
    """The running sub-agents of one turn, by SDK agent id."""

    def __init__(self) -> None:
        self._running: dict[str, Child] = {}

    def owns(self, event: object, kind: str) -> bool:
        """Whether *event* belongs to a sub-agent and not to the turn's own agent."""
        return getattr(event, "agent_id", None) in self._running or kind.endswith(
            ("SUBAGENT_STARTED", "SUBAGENT_COMPLETED", "SUBAGENT_FAILED")
        )

    def translate(
        self,
        event: object,
        kind: str,
        data: dict[str, Any],  # type: ignore[explicit-any]
    ) -> SubAgentStarted | Child | None:
        """The start or completion an owned *event* reports; ``None`` for one only counted."""
        from omnigent.inner.copilot_executor import _accumulate_usage

        agent_id = getattr(event, "agent_id", None)
        if kind.endswith("SUBAGENT_STARTED"):
            key = data["toolCallId"]
            self._running[agent_id or key] = Child(child_key=key, model=data.get("model"))
            return SubAgentStarted(
                child_key=key,
                title=data["agentDisplayName"],
                task=data.get("agentDescription", ""),
            )
        if kind.endswith(("SUBAGENT_COMPLETED", "SUBAGENT_FAILED")):
            child = self._running.pop(agent_id or data["toolCallId"], None)
            if child is not None:
                child.ok = not (kind.endswith("SUBAGENT_FAILED") or data.get("cancelled"))
                child.summary = data.get("error", "")
                child.model = data.get("firstDispatchedModel") or data.get("model") or child.model
            return child
        if agent_id and kind.endswith(("ASSISTANT_USAGE", "SUBAGENT_CONFIGURED")):
            child = self._running[agent_id]
            child.model = data.get("model") or child.model
            child.reasoning_effort = data.get("reasoningEffort") or child.reasoning_effort
            if kind.endswith("ASSISTANT_USAGE"):
                _accumulate_usage(child.counters, data)
        return None
