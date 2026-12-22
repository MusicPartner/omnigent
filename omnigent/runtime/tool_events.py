"""Normalised tool events: one path from a harness's tool activity to policies and approvals.

A harness reports pre-tool, result, permission and question activity as a
:class:`ToolCallEvent`. Its :class:`ToolVocabulary` names the call for policies, a
:class:`ToolNameDialect` renames it for the platform, and the :class:`ToolEventPort`
evaluates it through the existing policy path. The runtime adapter calls
:func:`prepare_executor` once per turn, which gives each executor its port. An
:class:`AskDispositionProvider` settles an ASK without a card, for the server's native and
MCP ASK gates.

Registries accept registrations until their first read, then freeze.
"""

from __future__ import annotations

import logging
import secrets
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal, Protocol

if TYPE_CHECKING:
    from omnigent.entities import Conversation
    from omnigent.policies.types import PolicyResult
    from omnigent.runtime.harnesses._executor_adapter import ExecutorAdapter
    from omnigent.server.feature_flags import FeatureFlags

logger = logging.getLogger(__name__)

# ``pending`` is no verdict to act on: the call's other path is still being evaluated, or the
# verdict is one this version does not know. It is never an allow.
PolicyAction = Literal["allow", "ask", "deny", "pending"]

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

    if not (vocabulary_of(executor) or _PLAIN_NAMES).exposes_question_tool(executor):
        return system_prompt
    return append_framework_instructions(system_prompt, (QUESTION_TOOL_INSTRUCTION,)) or ""


_ACTIONS: dict[str, PolicyAction] = {
    "pending": "pending",  # the marker of a call whose first evaluation still runs
    "POLICY_ACTION_UNSPECIFIED": "allow",  # the server's answer when no policy applies
    "POLICY_ACTION_ALLOW": "allow",
    "POLICY_ACTION_ASK": "ask",
    "POLICY_ACTION_DENY": "deny",
}
_MAX_REMEMBERED_CALLS = 2048
_PORT_ATTR = "_tool_event_port"


@dataclass(frozen=True)
class ToolCallEvent:
    harness: str
    call_id: str | None
    vendor_name: str  # "shell", "view", ACP title, Codex item type
    vendor_kind: str | None  # ACP "execute"/"read", Copilot permission kind
    arguments: Mapping[str, object]
    cwd: str | None
    source: Literal["pre_tool_hook", "permission_request"]
    # What decides a permission request besides policy.
    permission_mode: str = ""
    managed_approval: bool = False  # managed settings require a person's approval
    needs_reviewer: bool = False  # the mode promises that a person decides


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
    verdict: str = field(default="", compare=False)  # the action policies named, if any


@dataclass(frozen=True)
class PermissionDecision:
    """Never a persistent trust option: a web verdict maps to the one-time options only."""

    outcome: Literal["approve_once", "reject", "cancelled"]
    option_id: str | None = None
    feedback: str | None = None
    cancel_turn: bool = True
    declined: bool = False  # a person refused the card


@dataclass(frozen=True)
class ToolResultEvent:
    harness: str
    call_id: str | None
    name: str
    output: object


@dataclass(frozen=True)
class ToolVocabulary:
    """Per-harness mapping from vendor events to policy input.

    Policies see the vendor's own name unless a harness overrides :meth:`policy_call`.
    """

    harness: str
    executor: str  # dotted path of the executor class that reports the events
    # ``False``: a declined card refuses its own call and the turn goes on.
    decline_cancels_turn: bool = True
    # The answer to a call that policies did not settle.
    on_error: ToolDecision = ToolDecision("deny", "policy check failed")
    without_evaluator: ToolDecision = ToolDecision("deny", "no policy evaluator is wired")
    on_unknown: PolicyAction = "pending"  # an action this version does not know
    on_empty: PolicyAction = "allow"  # a verdict that names no action
    default_reason: str = "blocked by policy"

    def policy_call(self, event: ToolCallEvent) -> PolicyToolCall:
        return PolicyToolCall(event.vendor_name, dict(event.arguments))

    def exposes_question_tool(self, executor: object) -> bool:
        """Whether the model of this *executor* has a tool that shows the question card."""
        return bool(getattr(executor, "exposes_question_tool", False))


_PLAIN_NAMES = ToolVocabulary("", "")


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


def _vocabulary(harness: str) -> ToolVocabulary:
    return vocabulary_for(harness) or _PLAIN_NAMES


def vocabulary_of(executor: object) -> ToolVocabulary | None:
    """The vocabulary registered for *executor*'s class or a base of it."""
    classes = {f"{cls.__module__}.{cls.__qualname__}" for cls in type(executor).__mro__}
    return next((v for v in _vocabularies.items() if v.executor in classes), None)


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
_Reviewer = Callable[[str, dict[str, object]], Awaitable[bool]]
_QuestionBridge = Callable[[dict[str, object]], Awaitable[Mapping[str, object] | str]]
_FormBridge = Callable[[str, Mapping[str, object]], Awaitable[Mapping[str, object]]]


def _decision(
    vocabulary: ToolVocabulary, action: str, reason: str, data: object = None
) -> ToolDecision:
    settled = _ACTIONS.get(action, vocabulary.on_unknown) if action else vocabulary.on_empty
    return ToolDecision(settled, reason, data if isinstance(data, Mapping) else None, action)


async def _evaluate_once(
    evaluate: _Evaluator | None,
    evaluated: EvaluatedToolCalls,
    call_id: object,
    call: PolicyToolCall,
    cwd: str | None,
    vocabulary: ToolVocabulary,
) -> ToolDecision:
    """One evaluation per call id; without an evaluator no policy applies."""
    previous = evaluated.claim(call_id)
    if previous is not None:
        return _decision(vocabulary, *previous)
    if evaluate is None:
        return ToolDecision("allow", "")
    data: dict[str, object] = {"name": call.name, "arguments": call.arguments}
    if cwd:
        data["_hook_cwd"] = cwd
    verdict = await evaluate("PHASE_TOOL_CALL", data)
    action = getattr(verdict, "action", "") or ""
    reason = getattr(verdict, "reason", "") or vocabulary.default_reason
    evaluated.record(call_id, action, reason)
    return _decision(vocabulary, action, reason)


async def evaluate_tool_call(
    evaluate: _Evaluator | None,
    evaluated: EvaluatedToolCalls,
    call_id: object,
    call: PolicyToolCall,
    cwd: str | None,
    harness: str = "",
) -> ToolDecision:
    """Evaluate one tool call once per id.

    The vocabulary of *harness* answers a call that policies did not settle; the default
    denies one that cannot be evaluated.
    """
    vocabulary = _vocabulary(harness)
    if evaluate is None:
        return vocabulary.without_evaluator
    try:
        return await _evaluate_once(evaluate, evaluated, call_id, call, cwd, vocabulary)
    except Exception:
        logger.exception("%s policy evaluation failed: tool=%s", harness, call.name)
        failed = vocabulary.on_error
        evaluated.record(call_id, f"POLICY_ACTION_{failed.action.upper()}", failed.reason)
        return failed


class BridgePort:
    """The port over the bridges the runtime adapter installs on one executor.

    The executor's bridge attributes are read at each call; ``None`` means no evaluator or no
    reviewer. The adapter's bridges fail closed with no turn (TOOL_CALL denies, advisory phases
    allow), as ``FAIL_CLOSED_PHASES`` says; the harness's vocabulary declares every other answer
    to a call that policies did not settle.
    """

    def __init__(self, executor: object) -> None:
        self._executor = executor
        self.evaluated = EvaluatedToolCalls()
        self.question_bridge: _QuestionBridge | None = None

    @property
    def _evaluate(self) -> _Evaluator | None:
        return getattr(self._executor, "_policy_evaluator", None)

    def policy_call(self, event: ToolCallEvent) -> PolicyToolCall:
        """*event* as policies and the approval card see it."""
        return apply_dialects(event, _vocabulary(event.harness).policy_call(event))

    async def pre_tool(self, event: ToolCallEvent) -> ToolDecision:
        return await evaluate_tool_call(
            self._evaluate,
            self.evaluated,
            event.call_id,
            self.policy_call(event),
            event.cwd,
            event.harness,
        )

    async def tool_result(self, event: ToolResultEvent) -> ToolDecision:
        from omnigent.policies.types import FAIL_CLOSED_PHASES

        phase = "PHASE_TOOL_RESULT"
        try:
            if self._evaluate is None:
                raise RuntimeError("no policy evaluator is wired")
            verdict = await self._evaluate(phase, {"name": event.name, "result": event.output})
        except Exception:
            return ToolDecision(
                "deny" if phase in FAIL_CLOSED_PHASES else "allow", "policy check failed"
            )
        return _decision(
            _PLAIN_NAMES,
            getattr(verdict, "action", "") or "",
            getattr(verdict, "reason", "") or "",
            getattr(verdict, "data", None),
        )

    async def permission(self, event: ToolCallEvent) -> PermissionDecision:
        """Decide a permission request by policy, then the mode, then a person.

        A failed evaluation raises, so the harness answers it with its own error path.
        """
        vocabulary = _vocabulary(event.harness)
        call = self.policy_call(event)
        policy = await _evaluate_once(
            self._evaluate, self.evaluated, event.call_id, call, event.cwd, vocabulary
        )
        if policy.action == "deny":
            return _refusal(f"Denied by Omnigent policy: {policy.reason}")
        bypass = event.permission_mode == "bypassPermissions" and not event.managed_approval
        if bypass and policy.action == "allow":
            logger.info(
                "%s permission allowed (bypassPermissions): tool=%s", event.harness, call.name
            )
            return PermissionDecision("approve_once")
        reviewer: _Reviewer | None = getattr(self._executor, "_elicitation_handler", None)
        if reviewer is not None:
            if await reviewer(call.name, call.arguments):
                return PermissionDecision("approve_once")
            return PermissionDecision(
                "reject",
                feedback="Denied via Omnigent approval UI",
                cancel_turn=vocabulary.decline_cancels_turn,
                declined=True,
            )
        if event.managed_approval:
            return _refusal("Managed approval required")
        if policy.action == "ask" or event.needs_reviewer:
            name = event.harness.capitalize()
            return _refusal(f"{name} requested approval but no UI is available")
        # No reviewer and no mode that promises one: approved, a pending or unknown verdict too.
        return PermissionDecision("approve_once")

    async def ask_question(self, tool_input: Mapping[str, object]) -> Mapping[str, object] | str:
        if self.question_bridge is None:
            return "The question card is not available in this session; ask in plain text."
        return await self.question_bridge(dict(tool_input))

    async def form_elicitation(
        self, server: str, params: Mapping[str, object]
    ) -> Mapping[str, object]:
        form: _FormBridge | None = getattr(self._executor, "_form_elicitation_handler", None)
        return {"action": "cancel"} if form is None else await form(server, params)


def _refusal(feedback: str) -> PermissionDecision:
    """A refusal no person made; the turn goes on without the call."""
    return PermissionDecision("reject", feedback=feedback, cancel_turn=False)


def tool_event_port(executor: object) -> BridgePort:
    """The one port of *executor*, created on first use."""
    port = getattr(executor, _PORT_ATTR, None)
    if port is None:
        port = BridgePort(executor)
        setattr(executor, _PORT_ATTR, port)
    return port


def install_port(adapter: ExecutorAdapter, executor: object) -> None:
    """Connect the port of a registered harness's *executor* to *adapter*'s bridges.

    Runs before the adapter fills the executor's empty bridge attributes. A bridge that is
    already set stays.
    """
    vocabulary = vocabulary_of(executor)
    if vocabulary is None:
        return
    port = tool_event_port(executor)
    if port.question_bridge is None:
        port.question_bridge = adapter._stable_ask_question_handler
    if vocabulary.decline_cancels_turn or getattr(executor, "_elicitation_handler", None):
        return
    # The runner reads this id prefix: declining such a card must not interrupt the turn.
    prefix = f"elicit_{vocabulary.harness}_permission_"

    async def review_one_call(tool_name: str, tool_input: dict[str, object]) -> bool:
        card = adapter._permission_card(tool_name, tool_input)
        result = await adapter._stable_form_elicitation_handler(
            prefix + secrets.token_hex(16), card
        )
        return result.action == "accept"

    executor._elicitation_handler = review_one_call  # type: ignore[attr-defined]


def prepare_executor(adapter: ExecutorAdapter, executor: object, instructions: str) -> str:
    """Install the port on *executor* and return its *instructions* for this turn."""
    install_port(adapter, executor)
    return with_question_tool_instruction(executor, instructions)
