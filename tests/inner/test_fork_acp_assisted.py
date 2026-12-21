"""Copilot CLI (ACP) permission and execution modes without launching a CLI or server."""

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from omnigent._fork import patches
from omnigent.inner import acp_assisted as assisted
from omnigent.inner import acp_copilot_policy_hook as hook
from omnigent.inner.acp_executor import AcpAgentConfig, AcpExecutor
from omnigent.inner.executor import ExecutorError

patches.install()

MODE_URL = "https://agentclientprotocol.com/protocol/session-modes#"


def executor(mode: str = "assisted") -> AcpExecutor:
    return AcpExecutor(AcpAgentConfig(command="copilot --acp", permission_mode=mode))


@pytest.mark.parametrize(
    "version,accepted",
    [("1.0.104", False), ("unknown", False), ("1.0.128", False), ("1.0.129", True)],
)
def test_version_floor(version: str, accepted: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        assisted.subprocess,
        "run",
        lambda *a, **kw: SimpleNamespace(stdout=f"GitHub Copilot CLI {version}.\n"),
    )
    if accepted:
        assisted.check_version("copilot")
    else:
        with pytest.raises(hook.HookUnavailableError, match=r"1\.0\.129"):
            assisted.check_version("copilot")


@pytest.mark.asyncio
async def test_assisted_forces_hook_before_review(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("COPILOT_HOME", str(tmp_path))
    monkeypatch.setattr(hook, "opted_in", lambda _: False)
    ex = executor()
    with pytest.raises(hook.HookUnavailableError, match="evaluator"):
        ex._build_spawn_env()
    evaluate = AsyncMock(return_value=SimpleNamespace(action="POLICY_ACTION_ALLOW"))
    ex._policy_evaluator = evaluate
    gate = assisted.AssistedGate(ex)
    gate.port = 1234
    ex._copilot_gate = gate
    env = ex._build_spawn_env()
    assert env[hook.ASK_ALL_ENV] == "1" and env["OMNIGENT_ACP_GATE_PORT"] == "1234"
    assert "COPILOT_ALLOW_ALL" not in env
    assert hook.hook_tampering(tmp_path / "hooks" / hook.HOOK_FILE_NAME) is None
    payload = {"toolName": "edit", "toolArgs": '{"path":"sample.txt"}'}
    assert await gate.decide(payload) is None
    evaluate.assert_awaited_once_with(
        "PHASE_TOOL_CALL", {"name": "write", "arguments": {"path": "sample.txt", "kind": "write"}}
    )
    evaluate.return_value = SimpleNamespace(action="POLICY_ACTION_DENY", reason="policy feedback")
    assert await gate.decide(payload) == {
        "permissionDecision": "deny",
        "permissionDecisionReason": "policy feedback",
    }
    evaluate.side_effect = RuntimeError()
    assert (await gate.decide(payload))["permissionDecision"] == "deny"


SHOWN = {
    "manual": "Permission policy: Manual Approval for this session. Tool requests need approval.",
    "assisted": "Permission policy: Assisted Permissions for this session. LLM review.",
    "allow-all": "Permission policy: Allow All for this session.",
}


class FakeCopilot:
    """A peer that answers slash commands with agent text and keeps one policy and mode."""

    def __init__(
        self, ex: AcpExecutor, policy: str, lifts_to: str = "", shown: str | None = None
    ) -> None:
        self.ex, self.policy, self.lifts_to, self.shown = ex, policy, lifts_to, shown
        self.mode = "agent"
        self.sent: list[str] = []
        self.call = AsyncMock(side_effect=self._reply)

    def options(self) -> list[dict]:
        return [{"id": "mode", "currentValue": f"{MODE_URL}{self.mode}"}]

    async def _reply(self, _ex: AcpExecutor, method: str, params: dict) -> dict:
        if method == "session/new":
            return {"result": {"sessionId": "s", "configOptions": self.options()}}
        if method == "session/set_config_option":
            self.mode = params["value"].removeprefix(MODE_URL)
            self.sent.append(f"mode:{self.mode}")
            if self.lifts_to and self.mode != "agent":
                self.policy = self.lifts_to
            return {"result": {"configOptions": self.options()}}
        command = params["prompt"][0]["text"]
        self.sent.append(command)
        if command.startswith("/permissions ") and command != "/permissions show":
            self.policy = {"default": "manual"}.get(command.split()[1], command.split()[1])
        text = "Done."
        if command == "/permissions show":
            text = SHOWN[self.policy] if self.shown is None else self.shown
        for update in (
            {"sessionUpdate": "agent_message_chunk", "content": {"text": text}},
            {"sessionUpdate": "config_option_update"},
        ):
            self.ex._queue.put_nowait({"method": "session/update", "params": {"update": update}})
        return {"result": {"stopReason": "end_turn"}}


@pytest.mark.parametrize(
    "mode,argument", [("manual", "default"), ("assisted", "assisted"), ("allow-all", "allow-all")]
)
async def test_confirms_mode(mode: str, argument: str) -> None:
    ex = executor(mode)
    peer = FakeCopilot(ex, policy="manual" if mode != "manual" else "assisted")
    await assisted.wrap_rpc(peer.call)(ex, "session/new", {})
    assert peer.sent == [f"/permissions {argument}", "/permissions show"]
    # Updates that are not the reply stay queued for the turn.
    assert ex._queue.qsize() == 2


@pytest.mark.parametrize(
    "mode,shown",
    [
        ("assisted", SHOWN["manual"]),
        ("manual", SHOWN["assisted"]),
        ("allow-all", SHOWN["manual"]),
        ("allow-all", SHOWN["assisted"]),
        ("allow-all", "Permission policy: Something New for this session."),
        ("allow-all", "Unrecognised reply"),
        ("manual", ""),
    ],
)
async def test_unconfirmed_mode_stops(mode: str, shown: str) -> None:
    ex = executor(mode)
    peer = FakeCopilot(ex, policy="manual", shown=shown)
    with pytest.raises(hook.HookUnavailableError, match="did not confirm"):
        await assisted.wrap_rpc(peer.call)(ex, "session/new", {})


async def test_rejected_command_stops() -> None:
    ex = executor("allow-all")
    original = AsyncMock(
        side_effect=[{"result": {"sessionId": "s"}}, {"error": {"message": "unknown command"}}]
    )
    with pytest.raises(hook.HookUnavailableError, match="rejected /permissions allow-all"):
        await assisted.wrap_rpc(original)(ex, "session/new", {})


@pytest.mark.parametrize("mode", ["manual", "assisted", "allow-all"])
async def test_no_blanket_permissions(mode: str) -> None:
    ex = executor(mode)
    ex._argv.append("--allow-all-tools")
    with pytest.raises(hook.HookUnavailableError, match="conflicts"):
        await ex._start_process()


@pytest.mark.parametrize("execution", ["plan", "autopilot"])
async def test_execution_mode_is_set_and_permissions_read_again(
    execution: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HARNESS_COPILOT_EXECUTION_MODE", execution)
    ex = executor("manual")
    peer = FakeCopilot(ex, policy="assisted")
    await assisted.wrap_rpc(peer.call)(ex, "session/new", {})
    assert peer.sent == [
        "/permissions default",
        "/permissions show",
        f"mode:{execution}",
        "/permissions show",
    ]


async def test_agent_mode_is_not_set_again(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HARNESS_COPILOT_EXECUTION_MODE", "agent")
    ex = executor("manual")
    peer = FakeCopilot(ex, policy="manual")
    await assisted.wrap_rpc(peer.call)(ex, "session/new", {})
    assert peer.sent == ["/permissions default", "/permissions show"]


async def test_autopilot_that_lifts_the_permissions_stops(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HARNESS_COPILOT_EXECUTION_MODE", "autopilot")
    ex = executor("manual")
    peer = FakeCopilot(ex, policy="manual", lifts_to="allow-all")
    with pytest.raises(hook.HookUnavailableError, match="did not confirm manual"):
        await assisted.wrap_rpc(peer.call)(ex, "session/new", {})


async def test_unconfirmed_execution_mode_stops(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HARNESS_COPILOT_EXECUTION_MODE", "plan")
    ex = executor("manual")
    peer = FakeCopilot(ex, policy="manual")

    async def refuse(_ex: AcpExecutor, method: str, params: dict) -> dict:
        if method == "session/set_config_option":
            return {"result": {"configOptions": peer.options()}}
        return await peer._reply(_ex, method, params)

    with pytest.raises(hook.HookUnavailableError, match="did not confirm the plan mode"):
        await assisted.wrap_rpc(AsyncMock(side_effect=refuse))(ex, "session/new", {})


@pytest.mark.parametrize(
    "mode,execution,expected",
    [
        ("manual", None, False),
        ("manual", "plan", False),
        ("manual", "autopilot", True),
        ("assisted", None, True),
        ("allow-all", None, True),
        ("auto", None, False),
    ],
)
def test_hook_is_mandatory_in_every_mode_but_manual(
    mode: str, execution: str | None, expected: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HARNESS_COPILOT_EXECUTION_MODE", execution or "")
    assert assisted.gated(executor(mode)) is expected


@pytest.mark.parametrize(
    "action,approved,decision",
    [
        ("POLICY_ACTION_ASK", True, None),
        ("POLICY_ACTION_ASK", False, "deny"),
        ("POLICY_ACTION_DENY", True, "deny"),
    ],
)
@pytest.mark.parametrize("mode", ["assisted", "allow-all"])
async def test_gate_asks_a_card_for_a_policy_ask(
    mode: str, action: str, approved: bool, decision: str | None
) -> None:
    ex = executor(mode)
    ex._policy_evaluator = AsyncMock(return_value=SimpleNamespace(action=action, reason="why"))
    ex._elicitation_handler = AsyncMock(return_value=approved)
    output = await assisted.AssistedGate(ex).decide({"toolName": "bash", "toolArgs": "{}"})
    assert (output or {}).get("permissionDecision") == decision
    assert ex._elicitation_handler.await_count == (action == "POLICY_ACTION_ASK")


@pytest.mark.parametrize("mode", ["assisted", "allow-all"])
async def test_ask_without_a_reviewer_denies(mode: str) -> None:
    ex = executor(mode)
    ex._policy_evaluator = AsyncMock(
        return_value=SimpleNamespace(action="POLICY_ACTION_ASK", reason="needs approval")
    )
    output = await assisted.AssistedGate(ex).decide({"toolName": "bash", "toolArgs": "{}"})
    assert output["permissionDecision"] == "deny"


async def test_parallel_allow_all_cards_are_answered_independently() -> None:
    ex = executor("allow-all")
    ex._policy_evaluator = AsyncMock(return_value=SimpleNamespace(action="POLICY_ACTION_ASK"))
    answers = {"first": True, "second": False}

    async def reviewer(_name: str, arguments: dict) -> bool:
        await asyncio.sleep(0)
        return answers[arguments["command"]]

    ex._elicitation_handler = reviewer
    gate = assisted.AssistedGate(ex)
    outputs = await asyncio.gather(
        *(gate.decide({"toolName": "bash", "toolArgs": {"command": c}}) for c in answers)
    )
    assert [(o or {}).get("permissionDecision") for o in outputs] == [None, "deny"]


async def refused_or_run(ex: AcpExecutor, text: object) -> list:
    async def inner(self, messages, *args, **kwargs):
        yield "ran"

    run = assisted.wrap_run_turn(inner)
    return [event async for event in run(ex, [{"role": "user", "content": text}])]


@pytest.mark.parametrize(
    "text",
    [
        "/permissions allow-all",
        "  /PERMISSIONS show",
        "/allow-all on",
        "/yolo",
        "/autopilot on",
        "/add-dir /",
        [{"type": "input_text", "text": "/permissions allow-all"}],
    ],
)
async def test_turn_cannot_change_the_modes(text: object) -> None:
    events = await refused_or_run(executor("manual"), text)
    assert len(events) == 1 and isinstance(events[0], ExecutorError)
    assert "not available in a turn" in events[0].message


@pytest.mark.parametrize(
    "text", ["fix the tests", "explain /permissions to me", "/compact", "", "/permissionsx"]
)
async def test_ordinary_turns_run(text: str) -> None:
    assert await refused_or_run(executor("manual"), text) == ["ran"]


@pytest.mark.parametrize("mode", ["auto", "manual", "bypassPermissions"])
async def test_every_copilot_turn_is_filtered_but_other_agents_are_not(mode: str) -> None:
    events = await refused_or_run(executor(mode), "/permissions allow-all")
    assert isinstance(events[0], ExecutorError)
    other = AcpExecutor(AcpAgentConfig(command="example"))
    assert await refused_or_run(other, "/permissions allow-all") == ["ran"]


@pytest.mark.asyncio
@pytest.mark.parametrize("once", [True, False])
@pytest.mark.parametrize("generic", [True, False])
async def test_residual_permission_never_grants_or_errors(once: bool, generic: bool) -> None:
    ex = AcpExecutor(AcpAgentConfig(command="example")) if generic else executor()
    ex._elicitation_handler = AsyncMock(return_value=True)
    feedback = "Please rewrite the command in a checkable form."
    ex._policy_evaluator = AsyncMock(
        return_value=SimpleNamespace(
            action="POLICY_ACTION_DENY", reason=feedback, data={"unattended_rejection": True}
        )
    )
    ex._send = AsyncMock()
    options = [
        {"kind": "allow_once", "optionId": "yes"},
        {"kind": "reject_always", "optionId": "never"},
    ]
    if once:
        options.append({"kind": "reject_once", "optionId": "no"})
    await ex._respond_to_agent_request(
        {"method": "session/request_permission", "id": 0, "params": {"options": options}}
    )
    outcome = {"outcome": "selected", "optionId": "no"} if once else {"outcome": "cancelled"}
    result = {"outcome": outcome}
    if generic:
        result["_meta"] = {"ai.omnigent/policyFeedback": feedback}
    ex._send.assert_awaited_once_with({"jsonrpc": "2.0", "id": 0, "result": result})
    ex._elicitation_handler.assert_not_awaited()


def test_waiting_hook_variant_and_tamper_rules(tmp_path: Path) -> None:
    short, long = hook.hook_file_content(), hook.hook_file_content(wait=True)
    assert '"timeoutSec": 10' in short and '"timeoutSec": 900' in long
    path = tmp_path / "hooks" / hook.HOOK_FILE_NAME
    hook.ensure_hook_file(tmp_path)
    assert path.read_text(encoding="utf-8") == short
    hook.ensure_hook_file(tmp_path, wait=True)
    assert path.read_text(encoding="utf-8") == long
    # A session without the wait keeps relying on a waiting file; it never rewrites it.
    hook.ensure_hook_file(tmp_path)
    assert path.read_text(encoding="utf-8") == long
    assert hook.hook_tampering(path) is None and hook.hook_tampering(path, wait=True) is None
    path.write_text(short, encoding="utf-8")
    assert hook.hook_tampering(path) is None
    assert "was changed" in hook.hook_tampering(path, wait=True)
    path.write_text(short.replace("10", "1"), encoding="utf-8")
    assert "was changed" in hook.hook_tampering(path)


@pytest.mark.parametrize("mode,wait", [("allow-all", True), ("assisted", True), ("manual", False)])
def test_executor_checks_the_hook_variant_its_mode_needs(
    mode: str, wait: bool, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("COPILOT_HOME", str(tmp_path))
    monkeypatch.setattr(hook, "opted_in", lambda _: mode == "manual")
    ex = executor(mode)
    ex._policy_evaluator = AsyncMock()
    gate = assisted.AssistedGate(ex)
    gate.port = 1234
    ex._copilot_gate = gate
    ex._build_spawn_env()
    path = tmp_path / "hooks" / hook.HOOK_FILE_NAME
    assert path.read_text(encoding="utf-8") == hook.hook_file_content(wait=wait)
    assert hook._executor_tampering(ex) is None
    path.write_text(hook.hook_file_content(), encoding="utf-8")
    assert (hook._executor_tampering(ex) is not None) is wait
