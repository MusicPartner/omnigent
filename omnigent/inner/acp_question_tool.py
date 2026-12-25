"""Give ACP agents an ``ask_user_question`` tool that shows Omnigent's question card.

ACP has no question method, and an agent such as the Copilot CLI does not answer
MCP elicitation, so an ACP agent had no way to put a choice to the user. This
module adds one tool to the Omnigent MCP relay the ACP executor already serves
(:mod:`omnigent.inner._acp_omnigent_mcp`). The runner answers it itself through
the executor's tool-event port, whose question bridge renders the
``ask_user_question`` card for the Claude SDK, Codex SDK and Copilot SDK too, and
returns the user's answers as the tool result.

The tool is not a server tool, so it stays out of the relay's dispatch
correlation: the executor reports its call as agent-run, and the transcript
shows it with its result like any other agent tool call. Wired by
:mod:`omnigent._fork.acp_question`.
"""

from __future__ import annotations

import functools
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from omnigent.inner.tool_event_wrappers import CHANGING_KINDS
from omnigent.runtime.tool_events import tool_event_port

logger = logging.getLogger(__name__)

ASK_USER_QUESTION_TOOL = "ask_user_question"
# The relay's MCP server name (``claude_native.bridge._MCP_SERVER_NAME``; a test
# pins them together so this module need not import the bridge).
_MCP_SERVER_NAME = "omnigent"

# The names an ACP agent may report for the relay's tool: bare, or prefixed with
# the relay's MCP server name in the shapes seen from ACP agents.
_TOOL_NAMES = frozenset(
    {
        ASK_USER_QUESTION_TOOL,
        f"{_MCP_SERVER_NAME}-{ASK_USER_QUESTION_TOOL}",
        f"{_MCP_SERVER_NAME}__{ASK_USER_QUESTION_TOOL}",
        f"mcp_{_MCP_SERVER_NAME}_{ASK_USER_QUESTION_TOOL}",
        f"mcp__{_MCP_SERVER_NAME}__{ASK_USER_QUESTION_TOOL}",
    }
)

_OPTION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "label": {"type": "string", "description": "Short answer text shown as a choice."},
        "description": {"type": "string", "description": "Optional one-line explanation."},
    },
    "required": ["label"],
}

_QUESTION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "question": {"type": "string", "description": "The full question to ask."},
        "header": {"type": "string", "description": "Optional short topic label."},
        "options": {"type": "array", "minItems": 1, "items": _OPTION_SCHEMA},
        "multiSelect": {
            "type": "boolean",
            "description": "Let the user pick more than one option. Defaults to false.",
        },
    },
    "required": ["question", "options"],
}

TOOL_SPEC: dict[str, Any] = {
    "name": ASK_USER_QUESTION_TOOL,
    "description": (
        "Ask the user through an interactive question card and wait for the answers. "
        "Call this tool instead of asking in chat whenever you need clarification, "
        "a decision, or an answer to an open-ended question. Offer at least one "
        "suggested answer per question; the user can choose an option or type their own answer. "
        "Returns {'answers': {question: answer}} where an answer is the "
        "chosen label, the typed text, or a list for multiSelect; any other result "
        "means the user did not answer."
    ),
    "parameters": {
        "type": "object",
        "properties": {"questions": {"type": "array", "minItems": 1, "items": _QUESTION_SCHEMA}},
        "required": ["questions"],
    },
}

_UNAVAILABLE = "The question card is not available in this session; ask in plain text."

ToolExecutor = Callable[..., Awaitable[object]]


def is_question_tool(name: str) -> bool:
    """Whether *name* is the relay's question tool, bare or server-prefixed."""
    return name in _TOOL_NAMES


async def ask_user_question(owner: Any, arguments: dict[str, Any]) -> dict[str, Any]:
    """Run one ``ask_user_question`` call: policy check, then the question card.

    A TOOL_CALL ``DENY`` refuses the call. ``ASK`` shows the card as usual: the
    question is itself the prompt, so no separate approval is asked for.

    :param owner: The ACP executor; supplies its port and ``_policy_evaluator``.
    :param arguments: The tool input, e.g. ``{"questions": [{"question": "Which
        fix?", "options": [{"label": "A"}, {"label": "B"}]}]}``.
    :returns: ``{"answers": {question: answer}}`` when the user answered,
        ``{"result": reason}`` when they did not, ``{"error": ...}`` when the
        call was refused or the card is unavailable.
    """
    port = tool_event_port(owner)
    if port.question_bridge is None:
        return {"error": _UNAVAILABLE}
    evaluator = getattr(owner, "_policy_evaluator", None)
    if evaluator is not None:
        try:
            verdict = await evaluator(
                "PHASE_TOOL_CALL", {"name": ASK_USER_QUESTION_TOOL, "arguments": arguments}
            )
        except Exception as exc:  # noqa: BLE001 - asking stays possible; the card is consent
            logger.warning("acp ask_user_question: policy evaluation failed: %s", exc)
        else:
            if getattr(verdict, "action", None) == "POLICY_ACTION_DENY":
                reason = getattr(verdict, "reason", None) or "blocked by policy"
                return {"error": f"ask_user_question was blocked: {reason}", "blocked": True}
    outcome = await port.ask_question(arguments)
    answers = outcome.get("answers") if isinstance(outcome, dict) else None
    if isinstance(answers, dict) and answers:
        return {"answers": answers}
    return {"result": outcome if isinstance(outcome, str) and outcome else _UNAVAILABLE}


def with_question_tool(owner: Any, tool_executor: ToolExecutor) -> ToolExecutor:
    """Answer the question tool on the runner; pass every other call to *tool_executor*."""

    @functools.wraps(tool_executor)
    async def execute(name: str, arguments: dict[str, Any], **kwargs: Any) -> object:
        if name == ASK_USER_QUESTION_TOOL:
            return await ask_user_question(owner, arguments)
        return await tool_executor(name, arguments, **kwargs)

    return execute


def wrap_session_mcp_servers(original: Callable[[Any], Any]) -> Callable[[Any], Any]:
    """Serve the question tool on the relay, outside the dispatch correlation.

    The relay is started from ``_omnigent_tools`` and ``_tool_executor`` inside
    *original*; both are swapped only for that synchronous call.
    """

    @functools.wraps(original)
    def _session_mcp_servers(self: Any) -> Any:
        tools = self._omnigent_tools
        executor = getattr(self, "_tool_executor", None)
        if executor is None or tool_event_port(self).question_bridge is None:
            return original(self)
        self._omnigent_tools = [*tools, TOOL_SPEC]
        self._tool_executor = with_question_tool(self, executor)
        try:
            servers = original(self)
        finally:
            self._omnigent_tools = tools
            self._tool_executor = executor
        self._bridge_tool_aliases = frozenset(
            alias for alias in self._bridge_tool_aliases if not is_question_tool(alias)
        )
        return servers

    return _session_mcp_servers


def wrap_ask_user(original: Callable[..., Awaitable[Any]]) -> Callable[..., Awaitable[Any]]:
    """Allow a permission request for the question tool without an approval card.

    Reached only after TOOL_CALL policy, so a ``DENY`` has already refused it.
    """

    @functools.wraps(original)
    async def _ask_user(
        self: Any, tool_name: str, tool_input: dict[str, Any], params: dict[str, Any]
    ) -> Any:
        tool_call = params.get("toolCall")
        raw = tool_call.get("rawInput") if isinstance(tool_call, dict) else None
        raw_tool = raw.get("tool") if isinstance(raw, dict) else None
        # The agent picks the title: one on a command or a file change earns no exemption.
        changes = isinstance(tool_call, dict) and tool_call.get("kind") in CHANGING_KINDS
        if not changes and (
            is_question_tool(tool_name)
            or (isinstance(raw_tool, str) and is_question_tool(raw_tool))
        ):
            return True, None
        return await original(self, tool_name, tool_input, params)

    return _ask_user
