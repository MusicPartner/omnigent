"""ACP policy review without launching a CLI or server."""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from omnigent._fork import patches
from omnigent.inner import acp_assisted as assisted
from omnigent.inner import acp_copilot_policy_hook as hook
from omnigent.inner.acp_executor import AcpAgentConfig, AcpExecutor

patches.install()


def executor(mode: str = "assisted") -> AcpExecutor:
    return AcpExecutor(AcpAgentConfig(command="copilot --acp", permission_mode=mode))


@pytest.mark.parametrize("version", ["1.0.104", "unknown", "1.0.105", "1.0.128"])
def test_version_floor(version: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        assisted.subprocess,
        "run",
        lambda *a, **kw: SimpleNamespace(stdout=f"GitHub Copilot CLI {version}.\n"),
    )
    if version in ("unknown", "1.0.104"):
        with pytest.raises(hook.HookUnavailableError, match=r"1\.0\.105"):
            assisted.check_version("copilot")
    else:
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


def fake_copilot(ex: AcpExecutor, shown: str) -> AsyncMock:
    """A peer that answers each slash command with an agent message, then the prompt result."""

    async def reply(_ex: AcpExecutor, method: str, params: dict) -> dict:
        if method == "session/new":
            return {"result": {"sessionId": "s"}}
        command = params["prompt"][0]["text"]
        text = shown if command == "/permissions show" else "Done."
        for update in (
            {"sessionUpdate": "agent_message_chunk", "content": {"text": text}},
            {"sessionUpdate": "config_option_update"},
        ):
            ex._queue.put_nowait({"method": "session/update", "params": {"update": update}})
        return {"result": {"stopReason": "end_turn"}}

    return AsyncMock(side_effect=reply)


@pytest.mark.parametrize(
    "mode,argument", [("manual", "default"), ("assisted", "assisted"), ("allow-all", "allow-all")]
)
async def test_confirms_mode(mode: str, argument: str) -> None:
    ex = executor(mode)
    original = fake_copilot(ex, SHOWN[mode])
    await assisted.wrap_rpc(original)(ex, "session/new", {})
    sent = [c.args[2]["prompt"][0]["text"] for c in original.await_args_list[1:]]
    assert sent == [f"/permissions {argument}", "/permissions show"]
    # Updates that are not the reply stay queued for the turn.
    assert ex._queue.qsize() == 2


@pytest.mark.parametrize(
    "mode,shown",
    [
        ("assisted", SHOWN["manual"]),
        ("manual", SHOWN["assisted"]),
        ("allow-all", SHOWN["manual"]),
        ("allow-all", SHOWN["assisted"]),
        ("allow-all", "Unrecognised reply"),
        ("manual", ""),
    ],
)
async def test_unconfirmed_mode_stops(mode: str, shown: str) -> None:
    ex = executor(mode)
    with pytest.raises(hook.HookUnavailableError, match="did not confirm"):
        await assisted.wrap_rpc(fake_copilot(ex, shown))(ex, "session/new", {})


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


@pytest.mark.parametrize(
    "action,approved,decision",
    [
        ("POLICY_ACTION_ASK", True, None),
        ("POLICY_ACTION_ASK", False, "deny"),
        ("POLICY_ACTION_DENY", True, "deny"),
    ],
)
async def test_allow_all_gate_still_asks(
    action: str, approved: bool, decision: str | None
) -> None:
    ex = executor("allow-all")
    ex._policy_evaluator = AsyncMock(return_value=SimpleNamespace(action=action, reason="why"))
    ex._elicitation_handler = AsyncMock(return_value=approved)
    output = await assisted.AssistedGate(ex).decide({"toolName": "bash", "toolArgs": "{}"})
    assert (output or {}).get("permissionDecision") == decision
    assert ex._elicitation_handler.await_count == (action == "POLICY_ACTION_ASK")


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
