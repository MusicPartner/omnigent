"""Normalised tool events: one path from a harness's tool activity to policies and approvals.

A harness reports pre-tool and permission activity as a :class:`ToolCallEvent`. Its
:class:`ToolVocabulary` names the call for policies, a :class:`ToolNameDialect` renames it for
the platform, and the :class:`BridgePort` evaluates it through the existing policy path and
forwards the harness's questions to the person. The runtime adapter calls
:func:`prepare_executor` once per turn, which gives each executor its port. An
:class:`AskDispositionProvider` settles an ASK without a card, for the server's native and
MCP ASK gates.

Registries accept registrations until their first read, then freeze.
"""

from __future__ import annotations

import functools
import logging
import secrets
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, Literal, Protocol

if TYPE_CHECKING:
    from omnigent.entities import Conversation
    from omnigent.policies.types import PolicyResult
    from omnigent.runtime.harnesses._executor_adapter import ExecutorAdapter
    from omnigent.server.schemas import ElicitationRequestParams, ElicitationResult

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
# In a call's data: the server sends the value back once a person accepted the policy's card.
APPROVAL_MARK = "_approval_mark"
# In a call's data: the command runs in PowerShell, whatever the tool's name says.
POWERSHELL_MARK = "_runs_powershell"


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
    one_card: bool = False  # an accepted policy card also answers the agent's own question
    session_rule: str | None = None  # the tool "don't ask again" would cover; None offers nothing
    agent_approved: bool = False  # the agent's own review, which the mode relies on, approved it
    permission_errors_raise: bool = False  # this request handles policy errors itself


@dataclass(frozen=True)
class PolicyToolCall:
    """The ``data.name`` and arguments policies see; the name is public API."""

    name: str
    arguments: dict[str, object]


@dataclass(frozen=True)
class ToolDecision:
    action: PolicyAction
    reason: str
    data: Mapping[str, object] | None = None  # what the verdict carries besides its reason
    verdict: str = field(default="", compare=False)  # the action policies named, if any

    @property
    def settled(self) -> bool:
        """Policies named an allow or a deny this version knows; no vocabulary filled it in."""
        return _ACTIONS.get(self.verdict) in ("allow", "deny")


@dataclass(frozen=True)
class PermissionDecision:
    """Never a persistent trust option, unless the person picked it on the agent's own card."""

    outcome: Literal["approve_once", "reject", "cancelled"]
    option_id: str | None = None  # the agent's option the person picked
    feedback: str | None = None
    cancel_turn: bool = True
    declined: bool = False  # a person refused the card
    policy_refusal: ToolDecision | None = None  # the policy answer that refused the call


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
    # The adapter wires an evaluator before a turn, so only an executor used without one asks this.
    without_evaluator: ToolDecision = ToolDecision("deny", "no policy evaluator is wired")
    on_unknown: PolicyAction = "pending"  # an action this version does not know
    on_empty: PolicyAction = "allow"  # a verdict that names no action
    default_reason: str = "blocked by policy"
    # ``False``: a permission request whose evaluation failed gets ``on_error``, as a pre-tool
    # call does. ``True``: it raises, and the harness answers with its own error path.
    permission_error_raises: bool = True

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


@dataclass(frozen=True)
class PolicyAsk:
    """An ASK verdict awaiting its card, as the server's ASK gates see it."""

    session: Conversation
    tool: str
    phase: str
    reason: str | None
    # The card's id when the hook that asks keeps it over its retries.
    elicitation_id: str | None = None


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
        """Reject the ASK, or ``None`` to leave it to the next provider."""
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
    session: Conversation,
    tool: str | None,
    result: PolicyResult,
    phase: str,
    elicitation_id: str | None = None,
) -> AskDisposition | None:
    """The first provider's rejection of an ASK *result*, or ``None`` to show the card.

    An ask without a *tool*, such as one about a model request, goes by its phase.
    """
    name = tool or phase
    ask = PolicyAsk(session, name, phase, result.reason, elicitation_id)
    return next((d for p in _ask_dispositions.items() if (d := p.disposition(ask))), None)


class EvaluatedToolCalls:
    """Bounded cache that keeps one policy evaluation per call id across both paths."""

    def __init__(self) -> None:
        self._ids: OrderedDict[str, tuple[str, str]] = OrderedDict()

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
_Reviewer = Callable[[str, dict[str, object]], Awaitable[tuple[bool, str | None]]]
_SessionReviewer = Callable[[str, str, dict[str, object]], Awaitable[bool]]
_QuestionBridge = Callable[[dict[str, object]], Awaitable[Mapping[str, object] | str]]


class PolicyCard:
    """An evaluator for one call that knows whether a person accepted a policy's card for it.

    The verdict alone does not say: a policy that allows by itself gives the same one.
    """

    def __init__(self, evaluate: _Evaluator) -> None:
        self._evaluate = evaluate
        self.accepted = False

    async def __call__(self, phase: str, data: dict[str, object]) -> object:
        # New each time, so that no text of a policy can pass for it.
        mark = secrets.token_hex(16)
        verdict = await self._evaluate(phase, {**data, APPROVAL_MARK: mark})
        answer = getattr(verdict, "data", None)
        self.accepted = (
            getattr(verdict, "action", None) == "POLICY_ACTION_ALLOW"
            and isinstance(answer, Mapping)
            and answer.get(APPROVAL_MARK) == mark
        )
        return verdict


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
    """One evaluation per call id; without an evaluator the vocabulary answers."""
    if evaluate is None:
        return vocabulary.without_evaluator
    previous = evaluated.claim(call_id)
    if previous is not None:
        return _decision(vocabulary, *previous)
    data: dict[str, object] = {"name": call.name, "arguments": call.arguments}
    if cwd:
        data["_hook_cwd"] = cwd
    verdict = await evaluate("PHASE_TOOL_CALL", data)
    action = getattr(verdict, "action", "") or ""
    reason = getattr(verdict, "reason", "") or vocabulary.default_reason
    evaluated.record(call_id, action, reason)
    return _decision(vocabulary, action, reason, getattr(verdict, "data", None))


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
    reviewer. With no turn the adapter's evaluator denies a tool call; the harness's vocabulary
    declares every other answer to a call that policies did not settle.
    """

    def __init__(self, executor: object) -> None:
        self._executor = executor
        self.evaluated = EvaluatedToolCalls()
        self.question_bridge: _QuestionBridge | None = None
        # The tools a person said not to ask about again, for as long as this executor lives.
        self.session_rules: set[str] = set()
        # The card that offers this: the tool to cover, then the call's name and arguments.
        self.offer_session_rule: _SessionReviewer | None = None

    @property
    def _evaluate(self) -> _Evaluator | None:
        return getattr(self._executor, "_policy_evaluator", None)

    def policy_call(self, event: ToolCallEvent) -> PolicyToolCall:
        """*event* as policies and the approval card see it."""
        return apply_dialects(event, _vocabulary(event.harness).policy_call(event))

    async def pre_tool(
        self, event: ToolCallEvent, evaluate: _Evaluator | None = None
    ) -> ToolDecision:
        return await evaluate_tool_call(
            evaluate or self._evaluate,
            self.evaluated,
            event.call_id,
            self.policy_call(event),
            event.cwd,
            event.harness,
        )

    async def post_tool(self, call: PolicyToolCall, outcome: Mapping[str, object]) -> str | None:
        """Show policies what a finished call gave; a warning for the model when one objects.

        As with Claude Code's result hook, the model gets the warning beside the result, which
        is not withheld, and nothing when the check itself failed.

        :param outcome: ``{"tool_response": ...}``, or ``{"error": ...}`` of a call that failed.
        """
        from omnigent.native.native_policy_hook import (
            evaluation_response_to_hook_output,
            hook_payload_to_evaluation_request,
        )

        name = "PostToolUseFailure" if "error" in outcome else "PostToolUse"
        request: Any = hook_payload_to_evaluation_request(
            name, {"tool_name": call.name, "tool_input": call.arguments, **outcome}
        )
        evaluate = self._evaluate
        if request is None or evaluate is None:
            return None
        event = request["event"]
        data = {**event["data"], "request_data": event["request_data"], "fail_open": True}
        try:
            verdict = await evaluate(event["type"], data)
        except Exception:
            logger.exception("policy evaluation of a result failed: tool=%s", call.name)
            return None
        answer: Any = evaluation_response_to_hook_output(
            name,
            {
                "result": getattr(verdict, "action", None),
                "reason": getattr(verdict, "reason", None),
            },
        )
        return answer["hookSpecificOutput"]["additionalContext"] if answer else None

    async def permission(
        self, event: ToolCallEvent, reviewer: _Reviewer | None = None
    ) -> PermissionDecision:
        """Decide a permission request by policy, then the mode, then a person.

        *reviewer* is the harness's own card, which also returns the agent's option the person
        picked; without one the executor's yes/no bridge asks.
        """
        vocabulary = _vocabulary(event.harness)
        call = self.policy_call(event)
        evaluate = self._evaluate
        rules = self.session_rules
        card = PolicyCard(evaluate) if evaluate and event.one_card else None
        if vocabulary.permission_error_raises or event.permission_errors_raise:
            policy = await _evaluate_once(
                card or evaluate, self.evaluated, event.call_id, call, event.cwd, vocabulary
            )
        else:
            policy = await self.pre_tool(event, card)
        if rules is not self.session_rules:
            return _refusal("Turn cancelled")
        if policy.action == "deny":
            refusal = _refusal(f"Denied by Omnigent policy: {policy.reason}")
            return replace(refusal, policy_refusal=policy)
        if card and card.accepted:
            return PermissionDecision("approve_once")
        bypass = event.permission_mode == "bypassPermissions" and not event.managed_approval
        if bypass and policy.action == "allow":
            logger.info(
                "%s permission allowed (bypassPermissions): tool=%s", event.harness, call.name
            )
            return PermissionDecision("approve_once")
        if event.agent_approved and policy.action == "allow" and not event.managed_approval:
            logger.info(
                "%s permission allowed (agent's review): tool=%s", event.harness, call.name
            )
            return PermissionDecision("approve_once")
        ask = reviewer or getattr(self._executor, "_elicitation_handler", None)
        # Only where policies let the call run and the agent reports no managed setting that wants
        # a person to approve it.
        rule = event.session_rule
        if rule and policy.action == "allow" and not event.managed_approval:
            if rule in self.session_rules:
                logger.info("%s permission allowed (session rule): tool=%s", event.harness, rule)
                return PermissionDecision("approve_once")
            if ask and reviewer is None and self.offer_session_rule:
                ask = functools.partial(self.offer_session_rule, rule)
        if ask is not None:
            answer: Any = await ask(call.name, call.arguments)
            allowed, option_id = answer if reviewer else (answer, None)
            if allowed:
                return PermissionDecision("approve_once", option_id)
            return PermissionDecision(
                "reject",
                option_id,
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

    async def show(card: ElicitationRequestParams) -> ElicitationResult:
        return await adapter._stable_form_elicitation_handler(prefix + secrets.token_hex(16), card)

    async def review_one_call(tool_name: str, tool_input: dict[str, object]) -> bool:
        return (await show(adapter._permission_card(tool_name, tool_input))).action == "accept"

    async def offer_session_rule(rule: str, tool_name: str, tool_input: dict[str, object]) -> bool:
        rules = port.session_rules
        card = adapter._permission_card(tool_name, tool_input)
        result = await show(card.model_copy(update={"remember_scope": {"tool": rule}}))
        if result.action != "accept":
            return False
        if (result.content or {}).get("remember") is True:
            rules.add(rule)
        return True

    executor._elicitation_handler = review_one_call  # type: ignore[attr-defined]
    port.offer_session_rule = offer_session_rule


def prepare_executor(adapter: ExecutorAdapter, executor: object, instructions: str) -> str:
    """Install the port on *executor* and return its *instructions* for this turn."""
    install_port(adapter, executor)
    return with_question_tool_instruction(executor, instructions)
