"""The explicit review of a Copilot ACP plan, bound to its planning prompt."""

from __future__ import annotations

import functools
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from omnigent._fork.patches import Patch, register

if TYPE_CHECKING:
    from omnigent.inner.acp_executor import AcpExecutor
    from omnigent.server.schemas import ElicitationResult


@dataclass(frozen=True)
class PlanProposal:
    session: str
    prompt: int
    markdown: str

    def is_current(self, executor: AcpExecutor) -> bool:
        from omnigent.inner.acp_copilot_policy_hook import policy_turn

        return self.session == executor._session_id and self.prompt == policy_turn(executor)


async def review(executor: AcpExecutor, proposal: PlanProposal) -> ElicitationResult | None:
    import asyncio
    import uuid

    from omnigent.inner.acp_copilot_policy_hook import GATE_REVIEW_SECONDS
    from omnigent.server.schemas import ElicitationRequestParams

    handler = getattr(executor, "_form_elicitation_handler", None)
    if handler is None or not proposal.is_current(executor):
        return None
    try:
        async with asyncio.timeout(GATE_REVIEW_SECONDS):
            answer = await handler(
                f"elicit_copilot_permission_{uuid.uuid4().hex}",
                ElicitationRequestParams(
                    mode="form",
                    message="GitHub Copilot finished its plan and asks to begin with the work.",
                    phase="pre_tool_use",
                    policy_name="copilot_acp_plan",
                    exit_plan_mode={"plan": proposal.markdown},
                ),
            )
    except TimeoutError:
        return None
    return answer if proposal.is_current(executor) else None


_SUBMIT_SPEC = {
    "description": "Submit the finished Plan for review and end the turn without implementing it.",
    "parameters": {
        "type": "object",
        "properties": {
            "plan": {"type": "string", "description": "The complete plan in Markdown."}
        },
        "required": ["plan"],
    },
}


def submit(executor: Any, markdown: object) -> bool:
    from omnigent.inner.acp_copilot_policy_hook import policy_turn
    from omnigent.inner.copilot_cli_modes import applied, in_plan

    prompt = policy_turn(executor)
    if (
        not prompt
        or prompt not in executor._pending
        or not executor._session_id
        or applied(executor) is None
        or not in_plan(executor)
        or not isinstance(markdown, str)
        or not markdown.strip()
        or getattr(executor, "_copilot_plan_proposal", None) is not None
    ):
        return False
    executor._copilot_plan_proposal = PlanProposal(executor._session_id, prompt, markdown)
    return True


def _relay(original: Any, _module: Any) -> Any:
    @functools.wraps(original)
    def servers(self: Any) -> Any:
        from omnigent.inner.copilot_cli_modes import applied, in_plan
        from omnigent.inner.copilot_own_tools import SUBMIT_PLAN_TOOL

        execute = getattr(self, "_tool_executor", None)
        if execute is None or applied(self) is None or not in_plan(self, starting=True):
            return original(self)

        async def dispatch(name: str, arguments: dict, **kwargs: Any) -> object:
            if name != SUBMIT_PLAN_TOOL:
                return await execute(name, arguments, **kwargs)
            if submit(self, arguments.get("plan")):
                return {"result": "Plan submitted. End the turn without implementing it."}
            return {"error": "No active Plan turn can accept this plan."}

        tools = self._omnigent_tools
        self._omnigent_tools = [*tools, {"name": SUBMIT_PLAN_TOOL, **_SUBMIT_SPEC}]
        self._tool_executor = dispatch
        try:
            return original(self)
        finally:
            self._omnigent_tools = tools
            self._tool_executor = execute
            self._bridge_tool_aliases = frozenset(
                alias
                for alias in self._bridge_tool_aliases
                if not alias.endswith(SUBMIT_PLAN_TOOL)
            )

    return servers


register(
    Patch(
        "omnigent.inner.acp_executor",
        "AcpExecutor._session_mcp_servers",
        _relay,
        "f0b33a7870357c0b",
        "serve the typed Copilot ACP Plan submission on the existing relay",
        layer=2,
    )
)
register(
    Patch(
        "omnigent.inner.acp_executor",
        "AcpExecutor._form_elicitation_handler",
        lambda _original, _module: None,
        None,
        "connect ACP Plan reviews to the existing form bridge",
        create=True,
    )
)
