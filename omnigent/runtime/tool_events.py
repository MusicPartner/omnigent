"""Normalised tool events: one path from a harness's tool activity to policies and approvals.

A harness reports pre-tool, result, permission and question activity as a
:class:`ToolCallEvent`. Its :class:`ToolVocabulary` names the call for policies, a
:class:`ToolNameDialect` renames it for the platform, and the :class:`ToolEventPort`
evaluates it through the existing policy path. An :class:`AskDispositionProvider` settles
an ASK without a card, for the server's native and MCP ASK gates.

Registries accept registrations until their first read, then freeze.
"""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, Protocol

if TYPE_CHECKING:
    from omnigent.entities import Conversation
    from omnigent.policies.types import PolicyResult
    from omnigent.server.feature_flags import FeatureFlags

PolicyAction = Literal["allow", "ask", "deny"]

# Models print a multiple-choice question as plain text even when a question tool is
# listed, so no question card reaches the user. Appended by harnesses that expose such a
# tool; the wording is conditional.
QUESTION_TOOL_INSTRUCTION = (
    "Asking the user: when you need the user to choose between options or "
    "answer a question and you have a question tool (for example "
    "request_user_input, ask_user_question or AskUserQuestion), call that tool instead of writing "
    "the question and its options as plain text in your reply. Plain-text "
    "questions are only for when no such tool is available."
)


def with_question_tool_instruction(executor: object, system_prompt: str) -> str:
    """Append the question-tool instruction when *executor* exposes a question tool."""
    from omnigent.runtime.prompt import append_framework_instructions

    if not getattr(executor, "exposes_question_tool", False):
        return system_prompt
    return append_framework_instructions(system_prompt, (QUESTION_TOOL_INSTRUCTION,)) or ""


_ACTIONS: dict[str, PolicyAction] = {
    "POLICY_ACTION_ALLOW": "allow",
    "POLICY_ACTION_ASK": "ask",
    "POLICY_ACTION_DENY": "deny",
}
_MAX_REMEMBERED_CALLS = 2048


@dataclass(frozen=True)
class ToolCallEvent:
    harness: str
    call_id: str | None
    vendor_name: str  # "shell", "view", ACP title, Codex item type
    vendor_kind: str | None  # ACP "execute"/"read", Copilot permission kind
    arguments: Mapping[str, object]
    cwd: str | None
    source: Literal["pre_tool_hook", "permission_request"]


@dataclass(frozen=True)
class PolicyToolCall:
    """The ``data.name`` and arguments policies see; the name is public API."""

    name: str
    arguments: dict[str, object]


@dataclass(frozen=True)
class ToolDecision:
    action: PolicyAction
    reason: str
    data: Mapping[str, object] | None = None  # ALLOW with a substituted payload


@dataclass(frozen=True)
class PermissionDecision:
    """Never a persistent trust option: a web verdict maps to the one-time options only."""

    outcome: Literal["approve_once", "reject", "cancelled"]
    option_id: str | None = None
    feedback: str | None = None
    cancel_turn: bool = True


@dataclass(frozen=True)
class ToolResultEvent:
    harness: str
    call_id: str | None
    name: str
    output: object


class ToolVocabulary(Protocol):
    """Per-harness mapping from vendor events to policy input."""

    harness: str
    decline_cancels_turn: bool

    def policy_call(self, event: ToolCallEvent) -> PolicyToolCall: ...


class ToolNameDialect(Protocol):
    """Platform renaming applied after the vocabulary."""

    id: str

    def normalise(self, event: ToolCallEvent, call: PolicyToolCall) -> PolicyToolCall: ...


class ToolEventPort(Protocol):
    """What an executor calls. Fails closed with no active turn."""

    async def pre_tool(self, event: ToolCallEvent) -> ToolDecision: ...
    async def tool_result(self, event: ToolResultEvent) -> ToolDecision: ...
    async def permission(self, event: ToolCallEvent) -> PermissionDecision: ...
    async def ask_question(
        self, tool_input: Mapping[str, object]
    ) -> Mapping[str, object] | str: ...
    async def form_elicitation(
        self, server: str, params: Mapping[str, object]
    ) -> Mapping[str, object]: ...


@dataclass(frozen=True)
class PolicyAsk:
    """An ASK verdict awaiting its card, as the server's ASK gates see it."""

    session: Conversation
    flags: FeatureFlags
    tool: str
    phase: str
    reason: str | None
    ask_kind: str | None


@dataclass(frozen=True)
class AskDisposition:
    """Settle an ASK without a card. Deferred writes of the ASK are not applied."""

    feedback: str
    response_data: Mapping[str, object] | None = None  # e.g. {"unattended_rejection": True}

    def native_hook_body(self) -> dict[str, object]:
        """The deny envelope a native policy hook reads."""
        body: dict[str, object] = {"result": "POLICY_ACTION_DENY", "reason": self.feedback}
        if self.response_data:
            body["data"] = self.response_data
        return body


class AskDispositionProvider(Protocol):
    id: str

    def disposition(self, ask: PolicyAsk) -> AskDisposition | None:
        """Reject the ASK, or ``None`` to leave it to the next provider; reads its own flag."""
        ...


class _Registry[T]:
    def __init__(self) -> None:
        self._items: list[T] = []
        self._frozen = False

    def register(self, item: T) -> None:
        if self._frozen:
            raise RuntimeError("tool event registry already frozen")
        self._items.append(item)

    def items(self) -> tuple[T, ...]:
        """Every registration in order; the first read closes registration."""
        self._frozen = True
        return tuple(self._items)


_vocabularies = _Registry[ToolVocabulary]()
_dialects = _Registry[ToolNameDialect]()
_ask_dispositions = _Registry[AskDispositionProvider]()


def register_vocabulary(vocabulary: ToolVocabulary) -> None:
    _vocabularies.register(vocabulary)


def register_dialect(dialect: ToolNameDialect) -> None:
    _dialects.register(dialect)


def register_ask_disposition(provider: AskDispositionProvider) -> None:
    _ask_dispositions.register(provider)


def vocabulary_for(harness: str) -> ToolVocabulary | None:
    return next((v for v in _vocabularies.items() if v.harness == harness), None)


def apply_dialects(event: ToolCallEvent, call: PolicyToolCall) -> PolicyToolCall:
    """*call* renamed by every registered dialect, in registration order."""
    for dialect in _dialects.items():
        call = dialect.normalise(event, call)
    return call


def ask_disposition(
    flags: FeatureFlags, session: Conversation, tool: str, result: PolicyResult, phase: str
) -> AskDisposition | None:
    """The first provider's rejection of an ASK *result*, or ``None`` to show the card."""
    ask = PolicyAsk(session, flags, tool, phase, result.reason, result.ask_kind)
    return next((d for p in _ask_dispositions.items() if (d := p.disposition(ask))), None)


class EvaluatedToolCalls:
    """Bounded cache that keeps one policy evaluation per call id across both paths."""

    def __init__(self) -> None:
        self._ids: OrderedDict[str, tuple[str, str]] = OrderedDict()

    def seen(self, tool_call_id: object) -> bool:
        return isinstance(tool_call_id, str) and tool_call_id in self._ids

    def claim(self, tool_call_id: object) -> tuple[str, str] | None:
        """Return a previous verdict (or pending marker), or claim the call for evaluation."""
        if not isinstance(tool_call_id, str) or not tool_call_id:
            return None
        if tool_call_id in self._ids:
            return self._ids[tool_call_id]
        self._ids[tool_call_id] = ("pending", "")
        while len(self._ids) > _MAX_REMEMBERED_CALLS:
            self._ids.popitem(last=False)
        return None

    def record(self, tool_call_id: object, action: str, reason: str) -> None:
        if isinstance(tool_call_id, str) and tool_call_id in self._ids:
            self._ids[tool_call_id] = (action, reason)


_Evaluator = Callable[[str, dict[str, object]], Awaitable[object]]


def _decision(action: str, reason: str, data: object = None) -> ToolDecision:
    return ToolDecision(
        _ACTIONS.get(action, "allow"), reason, data if isinstance(data, Mapping) else None
    )


async def evaluate_tool_call(
    evaluate: _Evaluator,
    evaluated: EvaluatedToolCalls,
    call_id: object,
    call: PolicyToolCall,
    cwd: str | None,
) -> ToolDecision:
    """Evaluate one tool call once per id; an unevaluable call is denied, not run unchecked."""
    previous = evaluated.claim(call_id)
    if previous is not None:
        return _decision(*previous)
    data: dict[str, object] = {"name": call.name, "arguments": call.arguments}
    if cwd:
        data["_hook_cwd"] = cwd
    try:
        verdict = await evaluate("PHASE_TOOL_CALL", data)
        action = getattr(verdict, "action", "") or ""
        reason = getattr(verdict, "reason", "") or "blocked by policy"
    except Exception:
        action, reason = "POLICY_ACTION_DENY", "policy check failed"
    evaluated.record(call_id, action, reason)
    return _decision(action, reason)


class BridgePort:
    """The port over a runtime adapter's stable bridges, which hold the active turn.

    The bridges fail closed with no turn (TOOL_CALL denies, advisory phases allow), as
    ``FAIL_CLOSED_PHASES`` says; the port adds no fail mode of its own.
    """

    def __init__(
        self,
        *,
        evaluate: _Evaluator,
        approve: Callable[[str, dict[str, object]], Awaitable[bool]],
        ask: Callable[[Mapping[str, object]], Awaitable[Mapping[str, object] | str]],
        form: Callable[[str, Mapping[str, object]], Awaitable[Mapping[str, object]]],
        evaluated: EvaluatedToolCalls | None = None,
    ) -> None:
        self._evaluate = evaluate
        self._approve = approve
        self._ask = ask
        self._form = form
        self.evaluated = evaluated or EvaluatedToolCalls()

    def _policy_call(self, event: ToolCallEvent) -> PolicyToolCall:
        vocabulary = vocabulary_for(event.harness)
        call = (
            vocabulary.policy_call(event)
            if vocabulary
            else PolicyToolCall(event.vendor_name, dict(event.arguments))
        )
        return apply_dialects(event, call)

    async def pre_tool(self, event: ToolCallEvent) -> ToolDecision:
        return await evaluate_tool_call(
            self._evaluate, self.evaluated, event.call_id, self._policy_call(event), event.cwd
        )

    async def tool_result(self, event: ToolResultEvent) -> ToolDecision:
        from omnigent.policies.types import FAIL_CLOSED_PHASES

        phase = "PHASE_TOOL_RESULT"
        try:
            verdict = await self._evaluate(phase, {"name": event.name, "result": event.output})
        except Exception:
            return ToolDecision(
                "deny" if phase in FAIL_CLOSED_PHASES else "allow", "policy check failed"
            )
        return _decision(
            getattr(verdict, "action", ""),
            getattr(verdict, "reason", "") or "",
            getattr(verdict, "data", None),
        )

    async def permission(self, event: ToolCallEvent) -> PermissionDecision:
        call = self._policy_call(event)
        if await self._approve(call.name, call.arguments):
            return PermissionDecision("approve_once")
        vocabulary = vocabulary_for(event.harness)
        return PermissionDecision(
            "reject",
            feedback="Denied via Omnigent approval UI",
            cancel_turn=vocabulary.decline_cancels_turn if vocabulary else True,
        )

    async def ask_question(self, tool_input: Mapping[str, object]) -> Mapping[str, object] | str:
        return await self._ask(tool_input)

    async def form_elicitation(
        self, server: str, params: Mapping[str, object]
    ) -> Mapping[str, object]:
        return await self._form(server, params)
