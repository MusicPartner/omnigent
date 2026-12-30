"""Copilot CLI (ACP): a person's yes never beats a rule by which Copilot refuses a call."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from omnigent._fork import patches
from omnigent.inner import acp_assisted as assisted
from omnigent.inner import acp_copilot_policy_hook as hook
from omnigent.inner import copilot_cli_modes as cli_modes
from omnigent.inner.acp_executor import AcpAgentConfig, AcpExecutor
from omnigent.runtime.harnesses._scaffold import PolicyVerdictPayload
from omnigent.runtime.tool_events import APPROVAL_MARK
from tests.budgets import budget

patches.install()

ALLOW, DENY = "POLICY_ACTION_ALLOW", "POLICY_ACTION_DENY"
OPTIONS = [
    {"optionId": "once", "kind": "allow_once", "name": "Allow"},
    {"optionId": "always", "kind": "allow_always", "name": "Always allow"},
    {"optionId": "no", "kind": "reject_once", "name": "Deny"},
]
SHELL = ("powershell", {"command": "echo hi", "description": "Say hi"})
_REPOSITORY_HOOK = '{"version": 1, "hooks": {"preToolUse": [{"type": "command", "bash": "x"}]}}'


class Copilot:
    """The CLI with its own rules, the server's policy cards and the harness's own cards.

    The order is that of Copilot 1.0.129: a hook's ``allow``, and a yes to its ``ask``, end the
    check before the rules; without an answer the rules come first, then the mode.
    """

    def __init__(self, folder: Path, mode: str) -> None:
        self.cards: list[str] = []
        self.names: list[str] = []
        self.policy: str = ALLOW
        self.person = True
        self.rules: tuple[str, ...] = ()
        self.safe: tuple[str, ...] = ()
        self.mode = mode
        self.calls = 0
        self.ex = ex = AcpExecutor(
            AcpAgentConfig(command="copilot --acp", permission_mode=mode), cwd=str(folder)
        )
        ex._policy_evaluator = self._evaluate  # type: ignore[assignment]
        ex._elicitation_handler = self._ask  # type: ignore[assignment]
        ex._send = self._receive  # type: ignore[assignment]
        self.gate = assisted.AssistedGate(ex)
        ex._copilot_gate = self.gate  # type: ignore[attr-defined]
        self.gate.port = 1234
        hook.require_gate(ex, cli_modes.gated(ex))
        self.env = ex._build_spawn_env()
        hook.note_prompt_hook(ex)

    async def _evaluate(self, _phase: str, data: dict[str, Any]) -> PolicyVerdictPayload:
        self.names.append(data["name"])
        if self.policy != "card":
            return PolicyVerdictPayload(self.policy, "why")
        self.cards.append("policy")
        if not self.person:
            return PolicyVerdictPayload(DENY, "why")
        return PolicyVerdictPayload(ALLOW, None, {APPROVAL_MARK: data.get(APPROVAL_MARK)})

    async def _ask(self, _name: str, _arguments: dict[str, Any]) -> bool:
        self.cards.append("own")
        return self.person

    async def _receive(self, message: dict[str, Any]) -> None:
        self.reply = message["result"]["outcome"].get("optionId")

    async def request(self, call_id: str, tool: str, arguments: dict[str, Any]) -> bool:
        kind = hook._KINDS.get(tool, "other")
        call = {"toolCallId": call_id, "kind": kind, "title": tool, "rawInput": arguments}
        await self.ex._respond_to_agent_request(
            {
                "method": "session/request_permission",
                "id": 7,
                "params": {"toolCall": call, "options": OPTIONS},
            }
        )
        return self.reply == "once"

    async def runs(self, tool: str, arguments: dict[str, Any], call_id: str = "") -> bool:
        """Whether the CLI runs the call."""
        self.calls += 1
        call_id = call_id or f"call-{self.calls}"
        payload = {"toolName": tool, "toolArgs": json.dumps(arguments), "toolCallId": call_id}
        decision = (await self.gate.decide(payload) or {}).get("permissionDecision")
        if decision in ("allow", "deny"):
            return decision == "allow"
        if decision is None:
            if tool in self.rules:
                return False
            if tool in self.safe or self.mode == "allow-all":
                return True
        return await self.request(call_id, tool, arguments)


_Start = Callable[[], Copilot]


@pytest.fixture(
    params=[
        ("assisted", "agent", False),
        ("allow-all", "agent", False),
        ("manual", "plan", False),
        ("manual", "agent", False),
        ("assisted", "agent", True),
        ("allow-all", "agent", True),
        ("manual", "plan", True),
        ("manual", "agent", True),
    ],
    ids=lambda case: "-".join([*case[:2], "repository-hook" if case[2] else "plain"]),
)
def start(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> Iterator[_Start]:
    mode, execution, repository_hook = request.param
    folder = tmp_path / "work"
    folder.mkdir()
    if repository_hook:
        (folder / ".github" / "hooks").mkdir(parents=True)
        (folder / ".github/hooks/x.json").write_text(_REPOSITORY_HOOK, encoding="utf-8")
    monkeypatch.setenv("COPILOT_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("HARNESS_COPILOT_EXECUTION_MODE", execution)
    monkeypatch.setattr(hook, "opted_in", lambda _environ=None: True)
    started: list[Copilot] = []

    def begin() -> Copilot:
        started.append(Copilot(folder, mode))
        return started[-1]

    yield begin
    for copilot in started:
        hook.drop_plugin(copilot.ex)


@pytest.mark.parametrize("policy", ["card", ALLOW], ids=["card", "no-card"])
async def test_a_rule_of_copilot_beats_a_persons_yes(start: _Start, policy: str) -> None:
    copilot = start()
    copilot.policy, copilot.rules = policy, ("powershell",)
    assert await copilot.runs(*SHELL) is False


async def test_an_accepted_policy_card_is_the_only_card_and_the_call_runs(start: _Start) -> None:
    copilot = start()
    copilot.policy = "card"
    assert await copilot.runs(*SHELL) is True
    assert copilot.cards == ["policy"] and len(copilot.names) == 1


async def test_a_declined_call_does_not_run(start: _Start) -> None:
    copilot = start()
    copilot.person = False
    copilot.policy = "card"
    assert await copilot.runs(*SHELL) is False
    assert copilot.cards == ["policy"]


async def test_every_session_that_checks_calls_has_the_gate(start: _Start) -> None:
    """An ``ask`` of the hook itself would put the person's yes above the rules."""
    copilot = start()
    assert copilot.env[hook.GATE_PORT_ENV] == "1234"
    assert copilot.env["OMNIGENT_ACP_HOOK"].endswith("acp_assisted_hook.py")


async def test_a_call_that_policies_allow_is_asked_where_a_person_decides(start: _Start) -> None:
    """Also one that Copilot would run by itself, and once."""
    copilot = start()
    copilot.safe = ("powershell", "view")
    asks = hook.asks_person(copilot.ex)
    copilot.person = not asks
    assert await copilot.runs(*SHELL) is not asks
    assert copilot.cards == (["own"] if asks else [])
    # Copilot's own read-only tools need no card anywhere.
    copilot.cards.clear()
    assert await copilot.runs("view", {"path": "a.txt"}) is True
    assert copilot.cards == []


async def test_policies_see_each_call_once_under_one_name(start: _Start) -> None:
    """Whether the gate asks a person or Copilot sends its own request after it."""
    copilot = start()
    calls: list[tuple[str, dict[str, Any], str]] = [
        ("powershell", {"command": "dir"}, "sys_os_shell"),
        ("view", {"path": "a.txt"}, "sys_os_read"),
        ("edit", {"path": "a.txt", "old_str": "a", "new_str": "b"}, "sys_os_edit"),
        ("web_fetch", {"url": "https://example.com"}, "web_fetch"),
        ("github-list_issues", {}, "github-list_issues"),
    ]
    if copilot.mode == "assisted" and not hook.asks_person(copilot.ex):
        # Its reviewer lets them go; a request that it leaves over is always refused.
        copilot.safe = tuple(tool for tool, *_ in calls)
    for tool, arguments, _ in calls:
        assert await copilot.runs(tool, arguments) is True
    assert copilot.names == [name for *_, name in calls]
    if hook.asks_person(copilot.ex):
        assert copilot.cards == ["own"] * 4  # not for the file that is only read


@pytest.mark.parametrize("policy", [DENY, "POLICY_ACTION_LATER"])
async def test_a_refusal_gives_its_reason(start: _Start, policy: str) -> None:
    copilot = start()
    copilot.policy, copilot.person = policy, False
    payload = {"toolName": SHELL[0], "toolArgs": SHELL[1], "toolCallId": "c"}
    answer = await copilot.gate.decide(payload)
    assert answer is not None and answer["permissionDecision"] == "deny"
    assert answer["permissionDecisionReason"]
    if policy == DENY:
        assert answer["permissionDecisionReason"] == "why" and copilot.cards == []


async def _accept(copilot: Copilot, call_id: str = "c1") -> None:
    """A person accepts the call, and Copilot has not asked about it yet."""
    copilot.policy = "card"
    payload = {"toolName": SHELL[0], "toolArgs": SHELL[1], "toolCallId": call_id}
    assert await copilot.gate.decide(payload) is None
    assert copilot.cards == ["policy"]
    # From here on every other question is answered with no.
    copilot.policy, copilot.person = ALLOW, False
    copilot.cards.clear()


async def test_the_yes_answers_every_request_of_its_call(start: _Start) -> None:
    """For a call outside the workspace Copilot asks for the path, then for the call."""
    copilot = start()
    await _accept(copilot)
    checked = len(copilot.names)
    assert await copilot.request("c1", "powershell", {"path": "/elsewhere"}) is True
    assert await copilot.request("c1", *SHELL) is True
    assert copilot.cards == [] and len(copilot.names) == checked


async def test_two_calls_at_once_keep_their_own_yes(start: _Start) -> None:
    copilot = start()
    await _accept(copilot, "c1")
    copilot.person = True
    await _accept(copilot, "c2")
    copilot.policy = DENY
    assert await copilot.runs(*SHELL, call_id="c2") is False
    copilot.policy = ALLOW
    assert await copilot.request("c2", *SHELL) is False
    assert await copilot.request("c1", *SHELL) is True


@pytest.mark.parametrize(
    ("call_id", "tool", "arguments"),
    [
        pytest.param("c2", *SHELL, id="another-call"),
        pytest.param("c1", "powershell", {"command": "rm -rf build"}, id="other-arguments"),
        pytest.param("c1", "edit", {"fileName": "/w/a.txt", "diff": "x"}, id="a-file"),
    ],
)
async def test_the_yes_answers_no_other_request(
    start: _Start, call_id: str, tool: str, arguments: dict[str, Any]
) -> None:
    copilot = start()
    await _accept(copilot)
    assert await copilot.request(call_id, tool, arguments) is False


async def test_a_later_call_with_the_same_id_needs_its_own_yes(start: _Start) -> None:
    copilot = start()
    await _accept(copilot)
    copilot.policy = DENY
    assert await copilot.runs(*SHELL, call_id="c1") is False
    copilot.policy = ALLOW
    assert await copilot.request("c1", *SHELL) is False


async def test_the_yes_does_not_answer_the_end_of_a_plan(start: _Start) -> None:
    copilot = start()
    await _accept(copilot)
    params = {
        "toolCall": {"toolCallId": "c1", "kind": "switch_mode", "title": "Ready?"},
        "options": OPTIONS,
    }
    assert hook.was_accepted(copilot.ex, params) is False


async def test_a_hook_that_is_gone_ends_the_yes(start: _Start) -> None:
    copilot = start()
    await _accept(copilot)
    folder = Path(getattr(copilot.ex, hook._PLUGIN_ATTR).name)
    (folder / "hooks.json").write_text("{}", encoding="utf-8")
    assert await copilot.request("c1", *SHELL) is False
    assert copilot.cards == []


async def test_a_new_start_of_copilot_forgets_every_yes(start: _Start) -> None:
    copilot = start()
    await _accept(copilot)
    copilot.ex._build_spawn_env()
    hook.note_prompt_hook(copilot.ex)
    assert await copilot.request("c1", *SHELL) is False


async def test_the_yes_to_an_edit_answers_copilots_own_request(start: _Start) -> None:
    """It names the file in full, and shows a diff in the place of the arguments."""
    copilot = start()
    copilot.policy = "card"
    edit = {"path": "src/a.txt", "old_str": "a", "new_str": "b"}
    payload = {"toolName": "edit", "toolArgs": edit, "toolCallId": "c1"}
    assert await copilot.gate.decide(payload) is None
    asked = {"fileName": "/w/src/a.txt", "diff": "-a\n+b", "intention": "Edit"}
    assert await copilot.request("c1", "edit", asked) is True
    assert copilot.cards == ["policy"]


def test_the_notes_of_calls_that_copilot_never_asks_about_stay_few() -> None:
    ex = AcpExecutor(AcpAgentConfig(command="copilot --acp"))
    for number in range(1000):
        hook.note_accepted(ex, f"c{number}", {})
    noted = getattr(ex, hook._ACCEPTED_ATTR)
    assert len(noted) == hook._MOST_ACCEPTED and "c999" in noted
    for no_id in (None, "", 7):
        hook.note_accepted(ex, no_id, {})
    assert len(noted) == hook._MOST_ACCEPTED


async def test_an_open_card_does_not_end_its_turn(
    start: _Start, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The turn ends when its agent is silent for minutes, and Copilot waits in silence."""
    monkeypatch.setattr(assisted, "_STILL_WAITS_S", 0.01)
    copilot = start()
    answered = asyncio.Event()

    async def evaluate(_phase: str, _data: dict[str, Any]) -> PolicyVerdictPayload:
        await answered.wait()
        return PolicyVerdictPayload(DENY, "why")

    copilot.ex._policy_evaluator = evaluate  # type: ignore[assignment]
    payload = {"toolName": SHELL[0], "toolArgs": SHELL[1], "toolCallId": "c"}
    asking = asyncio.create_task(copilot.gate.decide(payload))
    said = await asyncio.wait_for(copilot.ex._queue.get(), budget(5))
    assert "id" not in said and said["method"] != "session/update"
    answered.set()
    # The reason of the card: a call refused without one would hold no turn.
    assert (await asking or {})["permissionDecisionReason"] == "why"


async def test_the_card_of_manual_mode_waits_as_long_as_a_question_of_copilot(
    start: _Start,
) -> None:
    copilot = start()
    folder = Path(getattr(copilot.ex, hook._PLUGIN_ATTR).name)
    hooks = json.loads((folder / "hooks.json").read_text(encoding="utf-8"))["hooks"]
    [entry] = hooks["preToolUse"]
    limit = hook.review_limit(copilot.ex) or hook.GATE_REVIEW_SECONDS
    # The server ends the card of a gated session in time; it knows no limit for the others.
    assert entry["timeoutSec"] == (900 if cli_modes.gated(copilot.ex) else 86_400)
    assert limit == entry["timeoutSec"] - 60
