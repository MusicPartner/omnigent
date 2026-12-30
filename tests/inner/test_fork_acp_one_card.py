"""Copilot CLI (ACP): one card for a call that a policy asks about, and no call without a yes."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from omnigent._fork import patches
from omnigent.inner import acp_assisted as assisted
from omnigent.inner import acp_copilot_policy_hook as hook
from omnigent.inner.acp_executor import AcpAgentConfig, AcpExecutor
from omnigent.runtime.harnesses._scaffold import PolicyVerdictPayload
from omnigent.runtime.tool_events import APPROVAL_MARK

patches.install()

ALLOW, DENY, ASK = "POLICY_ACTION_ALLOW", "POLICY_ACTION_DENY", "POLICY_ACTION_ASK"
OPTIONS = [
    {"optionId": "once", "kind": "allow_once", "name": "Allow"},
    {"optionId": "always", "kind": "allow_always", "name": "Always allow"},
    {"optionId": "no", "kind": "reject_once", "name": "Deny"},
]
SHELL = {"toolName": "powershell", "toolArgs": {"command": "echo hi"}, "toolCallId": "c1"}
REQUEST = {
    "toolCall": {
        "toolCallId": "c1",
        "title": "echo hi",
        "kind": "execute",
        "rawInput": {"command": "echo hi"},
    },
    "options": OPTIONS,
}


class Session:
    """An executor, the server's policy cards and the harness's own cards.

    *policy* is what the server answers: ``accept``, ``decline`` and ``silence`` are what a
    person did with the card of a policy that asks, any other text is a verdict without a card.
    """

    def __init__(
        self, policy: str, own: bool | None = True, command: str = "copilot --acp", mode="manual"
    ) -> None:
        self.cards: list[str] = []
        self.policy = policy
        self.ex = AcpExecutor(AcpAgentConfig(command=command, permission_mode=mode))
        self.ex._policy_evaluator = self._evaluate  # type: ignore[assignment]

        async def ask(_name: str, _arguments: dict[str, Any]) -> bool:
            self.cards.append("own")
            return bool(own)

        if own is not None:
            self.ex._elicitation_handler = ask  # type: ignore[assignment]
        self.gate = assisted.AssistedGate(self.ex)

    async def _evaluate(self, _phase: str, data: dict[str, Any]) -> PolicyVerdictPayload:
        await asyncio.sleep(0)
        if self.policy not in ("accept", "decline", "silence"):
            return PolicyVerdictPayload(self.policy, "why")
        self.cards.append("policy")
        if self.policy != "accept":
            return PolicyVerdictPayload(DENY, "why")
        return PolicyVerdictPayload(ALLOW, None, {APPROVAL_MARK: data.get(APPROVAL_MARK)})

    async def runs(self, payload: dict[str, Any], request: dict[str, Any]) -> bool:
        """Whether Copilot runs the call: its hook first, then its question if nothing decided."""
        output = await self.gate.decide(payload) or {}
        if decision := output.get("permissionDecision"):
            return decision == "allow"
        allowed, _ = await self.ex._decide_permission(request)
        return allowed


@pytest.mark.parametrize(
    ("policy", "own", "cards", "runs"),
    [
        pytest.param("accept", False, ["policy"], True, id="accepted"),
        pytest.param("decline", True, ["policy"], False, id="declined"),
        pytest.param("silence", True, ["policy"], False, id="no-answer"),
        pytest.param(DENY, True, [], False, id="denied"),
        pytest.param(ALLOW, True, ["own"], True, id="no-policy-card"),
        pytest.param(ALLOW, False, ["own"], False, id="no-policy-card-declined"),
    ],
)
@pytest.mark.parametrize("plan", [True, False])
async def test_one_card_for_one_call(
    plan: bool, policy: str, own: bool, cards: list[str], runs: bool
) -> None:
    """Manual with Plan sends each call to the gate first; Manual alone only asks."""
    session = Session(policy, own)
    if plan:
        ran = await session.runs(SHELL, REQUEST)
    else:
        ran, _ = await session.ex._decide_permission(REQUEST)
    assert (session.cards, ran) == (cards, runs)


async def test_a_server_that_sends_no_mark_back_leaves_every_question() -> None:
    session = Session("accept", own=False)
    evaluate = session.ex._policy_evaluator

    async def older_server(phase: str, data: dict[str, Any]) -> object:
        return await evaluate(phase, {**data, APPROVAL_MARK: None})  # type: ignore[misc]

    session.ex._policy_evaluator = older_server  # type: ignore[assignment]
    assert await session.runs(SHELL, REQUEST) is False
    # The policies are asked once for the call; the person still answers Copilot's own question.
    assert session.cards == ["policy", "own"]


async def test_an_accepted_card_grants_this_call_alone() -> None:
    session = Session("accept")
    allowed, option = await session.ex._decide_permission(REQUEST)
    outcome = session.ex._permission_outcome(REQUEST, allow=allowed, option_id=option)
    assert outcome["outcome"] == {"outcome": "selected", "optionId": "once"}
    assert await session.gate.decide(SHELL) is None


@pytest.mark.parametrize(
    "later",
    [
        pytest.param({**SHELL, "toolCallId": "c2"}, id="another-call"),
        pytest.param({**SHELL, "toolArgs": {"command": "rm -rf build"}}, id="other-arguments"),
        pytest.param({**SHELL, "agentId": "a"}, id="sub-agent"),
        pytest.param(SHELL, id="again"),
    ],
)
async def test_an_accepted_card_says_nothing_about_a_later_call(later: dict[str, Any]) -> None:
    session = Session("accept", own=False)
    assert await session.gate.decide(SHELL) is None
    session.policy = ALLOW
    command = {"command": later["toolArgs"]["command"]}
    asked = {"toolCallId": later["toolCallId"], "rawInput": command}
    request = {**REQUEST, "toolCall": {**REQUEST["toolCall"], **asked}}
    assert await session.runs(later, request) is False
    assert session.cards == ["policy", "own"]


async def test_parallel_calls_that_look_the_same_each_need_their_yes() -> None:
    session = Session("accept")
    answers = iter(["accept", "decline"])
    evaluate = session.ex._policy_evaluator

    async def one_by_one(phase: str, data: dict[str, Any]) -> object:
        session.policy = next(answers)
        verdict = evaluate(phase, data)
        verdict.send(None)  # type: ignore[union-attr] - reads the answer before the next call
        try:
            verdict.send(None)  # type: ignore[union-attr]
        except StopIteration as done:
            return done.value
        raise AssertionError

    session.ex._policy_evaluator = one_by_one  # type: ignore[assignment]
    outputs = await asyncio.gather(*(session.gate.decide(SHELL) for _ in range(2)))
    assert [(output or {}).get("permissionDecision") for output in outputs] == [None, "deny"]


@pytest.mark.parametrize(
    "data",
    [
        None,
        {},
        {APPROVAL_MARK: True},
        {APPROVAL_MARK: None},
        {APPROVAL_MARK: "the mark of another check"},
        {"approved": True},
    ],
)
@pytest.mark.parametrize("plan", [True, False])
async def test_only_the_servers_own_mark_counts_as_a_persons_yes(
    plan: bool, data: dict[str, Any] | None
) -> None:
    session = Session(ALLOW, own=False)

    async def evaluate(_phase: str, _data: dict[str, Any]) -> PolicyVerdictPayload:
        return PolicyVerdictPayload(ALLOW, None, data)

    session.ex._policy_evaluator = evaluate  # type: ignore[assignment]
    if plan:
        assert await session.gate.decide(SHELL) is None
    assert (await session.ex._decide_permission(REQUEST))[0] is False
    assert session.cards == ["own"]


@pytest.mark.parametrize("action", [DENY, ASK, "POLICY_ACTION_LATER", ""])
async def test_a_mark_on_any_other_verdict_approves_nothing(action: str) -> None:
    session = Session(ALLOW, own=False)

    async def evaluate(_phase: str, data: dict[str, Any]) -> PolicyVerdictPayload:
        return PolicyVerdictPayload(action, "why", {APPROVAL_MARK: data.get(APPROVAL_MARK)})

    session.ex._policy_evaluator = evaluate  # type: ignore[assignment]
    assert (await session.gate.decide(SHELL) or {}).get("permissionDecision") == "deny"
    assert (await session.ex._decide_permission(REQUEST))[0] is False


@pytest.mark.parametrize("when", ["raises", "never answers"])
async def test_a_check_that_fails_approves_nothing(
    when: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(assisted, "GATE_REVIEW_SECONDS", 0.05)
    session = Session(ALLOW, own=False)

    async def evaluate(_phase: str, _data: dict[str, Any]) -> PolicyVerdictPayload:
        if when == "raises":
            raise RuntimeError
        await asyncio.Event().wait()
        raise AssertionError

    session.ex._policy_evaluator = evaluate  # type: ignore[assignment]
    assert (await session.gate.decide(SHELL) or {})["permissionDecision"] == "deny"


async def test_a_hook_lost_while_the_person_reads_the_card_approves_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Copilot may run the call without a permission request that would notice it."""
    session = Session("accept")
    looks = iter([None, hook._tampering_error()])

    async def lost_hook(_executor: object) -> object:
        return next(looks)

    monkeypatch.setattr(assisted, "lost_hook", lost_hook)
    assert (await session.gate.decide(SHELL) or {})["permissionDecision"] == "deny"


async def test_copilots_own_form_still_shows_after_a_policy_card() -> None:
    """A yes to the policy is no answer to the plan or to the question itself."""
    session = Session("accept")
    for tool in ("exit_plan_mode", "ask_user"):
        assert await session.gate.decide({"toolName": tool, "toolArgs": {}}) is None


def _with(**changes: Any) -> dict[str, Any]:
    return {**REQUEST, "toolCall": {**REQUEST["toolCall"], **changes}}


@pytest.mark.parametrize(
    "request_",
    [
        # No option for this call alone: a wider one is only sent when the person picks it.
        pytest.param({**REQUEST, "options": OPTIONS[1:]}, id="only-always"),
        # The end of a plan: the person picks how to go on.
        pytest.param({**REQUEST, "options": [OPTIONS[0], *OPTIONS]}, id="several-ways"),
        pytest.param(_with(kind="switch_mode"), id="switch-mode"),
        pytest.param(_with(kind="other", title="Some tool"), id="no-name"),
    ],
)
async def test_a_question_the_policy_card_did_not_ask_is_still_shown(
    request_: dict[str, Any],
) -> None:
    session = Session("accept")
    await session.ex._decide_permission(request_)
    assert session.cards == ["policy", "own"]


async def test_other_agents_keep_their_own_question() -> None:
    session = Session("accept", command="example --acp")

    async def evaluate(_phase: str, data: dict[str, Any]) -> PolicyVerdictPayload:
        assert APPROVAL_MARK not in data
        return PolicyVerdictPayload(ALLOW)

    session.ex._policy_evaluator = evaluate  # type: ignore[assignment]
    assert (await session.ex._decide_permission(REQUEST))[0] is True
    assert session.cards == ["own"]


@pytest.mark.parametrize("mode", ["manual", "assisted", "allow-all"])
async def test_the_gate_answers_the_same_in_every_mode(mode: str) -> None:
    session = Session("accept", mode=mode)
    answer: Callable[..., Any] = session.gate.decide
    assert await answer(SHELL) is None
    session.policy = ALLOW
    assert await answer(SHELL) is None
