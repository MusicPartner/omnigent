"""Copilot runtime permission modes and host policy boundaries."""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from omnigent._fork.copilot_native_calls import same_request
from omnigent.inner.copilot_executor import CopilotExecutor
from tests.inner.test_copilot_executor import _install_fake_copilot, _user
from tests.inner.test_copilot_executor_hook import (
    _hook_input,
    _recording_evaluator,
    _shell_permission,
)


@pytest.fixture(autouse=True)
def runtime_applies_the_requested_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    """The fake runtime reports the permission mode its session was created with."""

    def rpc(self) -> SimpleNamespace:
        mode = self._state["create_kwargs"][-1]["permissions"].get("mode") or "manual"
        # The readback only uses ``.mode.value``; no SDK type (Windows CI has no Copilot SDK).
        get_mode = AsyncMock(return_value=SimpleNamespace(mode=SimpleNamespace(value=mode)))
        return SimpleNamespace(permissions=SimpleNamespace(get_mode=get_mode))

    monkeypatch.setattr(
        "tests.inner.test_copilot_executor._FakeSession.rpc", property(rpc), raising=False
    )


@pytest.mark.parametrize("mode", ["manual", "assisted", "allow-all"])
async def test_runtime_mode_and_escalation(monkeypatch: pytest.MonkeyPatch, mode: str) -> None:
    state = _install_fake_copilot(monkeypatch, [[]])
    monkeypatch.setenv("HARNESS_COPILOT_PERMISSION_MODE", mode)
    executor = CopilotExecutor(github_token="fixture-token")
    try:
        _ = [event async for event in executor.run_turn([_user("hi")], [], "")]
        options = state["create_kwargs"][0]
        permissions = options["permissions"]
        # A spec's allow-all is applied only to a session the server enrolled.
        assert permissions.get("mode") == (None if mode == "allow-all" else mode)
        executor._policy_evaluator = _recording_evaluator()
        card = AsyncMock(return_value=False)
        executor._elicitation_handler = card
        hook = options["hooks"]["handlers"]["on_pre_tool_use"]
        assert await hook(_hook_input("bash", {"command": "pwd"}), {}) is None
        result = await permissions["on_request"](_shell_permission("pwd", "call-1"), {})
        card.assert_awaited_once()
        assert result.kind == "reject"
    finally:
        await executor.close()


@pytest.mark.parametrize("mode", ["manual", "assisted"])
async def test_denial_stops_both_paths(monkeypatch: pytest.MonkeyPatch, mode: str) -> None:
    _install_fake_copilot(monkeypatch)
    monkeypatch.setenv("HARNESS_COPILOT_PERMISSION_MODE", mode)
    executor = CopilotExecutor()
    evaluator = _recording_evaluator("POLICY_ACTION_DENY", "review required")
    executor._policy_evaluator = evaluator
    card = AsyncMock(return_value=True)
    executor._elicitation_handler = card
    request = _shell_permission("pwd", "call-1")
    result = await executor._on_permission_request(request, {})
    assert result.kind == "reject"
    assert "review required" in result.feedback
    output = await executor._sdk.pre_tool_use_hook(_hook_input("bash", {"command": "pwd"}), {})
    assert output == {"permissionDecision": "deny", "permissionDecisionReason": result.feedback}
    card.assert_not_awaited()
    assert len(evaluator.seen) == 1


@pytest.mark.parametrize("managed", [True, False])
async def test_assisted_escalation_without_ui(
    monkeypatch: pytest.MonkeyPatch, managed: bool
) -> None:
    _install_fake_copilot(monkeypatch)
    monkeypatch.setenv("HARNESS_COPILOT_PERMISSION_MODE", "assisted")
    executor = CopilotExecutor()
    executor._policy_evaluator = _recording_evaluator()
    request = _shell_permission("pwd", "call-1")
    request.managed_approval_required = managed
    result = await executor._on_permission_request(request, {})
    assert result.kind == "reject"
    if managed:
        assert result.feedback == "Managed approval required"


def _review(recommendation: str | None) -> dict[str, object]:
    """What the SDK hands over beside a request; a review that failed has no recommendation."""
    if recommendation is None:
        return {"assisted_approval_assessment": SimpleNamespace(status="failed", reason="timeout")}
    verdict = SimpleNamespace(value=recommendation)
    return {
        "assisted_approval_assessment": SimpleNamespace(status="completed", recommendation=verdict)
    }


@pytest.mark.parametrize(
    ("mode", "review", "policy", "managed", "kind", "cards"),
    [
        ("assisted", "approve", "POLICY_ACTION_ALLOW", False, "approve-once", 0),
        # Copilot wants a person, or its review gave no answer: the card, which is declined.
        ("assisted", "requireApproval", "POLICY_ACTION_ALLOW", False, "reject", 1),
        ("assisted", None, "POLICY_ACTION_ALLOW", False, "reject", 1),
        # Its approval counts for no policy and no managed setting.
        ("assisted", "approve", "POLICY_ACTION_ASK", False, "reject", 1),
        ("assisted", "approve", "POLICY_ACTION_DENY", False, "reject", 0),
        ("assisted", "approve", "POLICY_ACTION_ALLOW", True, "reject", 1),
        ("manual", "approve", "POLICY_ACTION_ALLOW", False, "reject", 1),
    ],
)
async def test_only_a_call_that_copilots_review_approved_runs_without_a_card(
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
    review: str | None,
    policy: str,
    managed: bool,
    kind: str,
    cards: int,
) -> None:
    _install_fake_copilot(monkeypatch)
    monkeypatch.setenv("HARNESS_COPILOT_PERMISSION_MODE", mode)
    executor = CopilotExecutor()
    executor._policy_evaluator = _recording_evaluator(policy)
    card = AsyncMock(return_value=False)
    executor._elicitation_handler = card
    request = _shell_permission("pwd", "call-1")
    request.managed_approval_required = managed
    result = await executor._on_permission_request(request, _review(review))
    assert (result.kind, card.await_count) == (kind, cards)


def _assisted(
    monkeypatch: pytest.MonkeyPatch, evaluator: object
) -> tuple[CopilotExecutor, AsyncMock]:
    _install_fake_copilot(monkeypatch)
    monkeypatch.setenv("HARNESS_COPILOT_PERMISSION_MODE", "assisted")
    executor = CopilotExecutor()
    executor._policy_evaluator = evaluator
    card = AsyncMock(return_value=False)
    executor._elicitation_handler = card
    return executor, card


@pytest.mark.parametrize("why", ["repository", "request", "hook", "plan", "asked", "prompt"])
async def test_copilots_review_does_not_stand_in_for_a_person(
    monkeypatch: pytest.MonkeyPatch, why: str
) -> None:
    executor, card = _assisted(monkeypatch, _recording_evaluator())
    sdk = executor._sdk
    request, review = _shell_permission("ls", "call-1"), _review("approve")
    arguments: dict[str, object] = {"command": "ls"}
    if why == "repository":  # its hook can change a call after the policies judged it
        sdk._repository_may_answer = True
    elif why == "request":
        request.request_sandbox_bypass = True
    elif why == "hook":  # the program leaves the wish out when no sandbox is set up
        arguments["requestSandboxBypass"] = True
    elif why == "plan":
        sdk.execution = "plan"
    elif why == "asked":
        request.kind = "hook"
    else:
        review["prompt_request"] = SimpleNamespace(kind="hook")
    await sdk.pre_tool_use_hook(_hook_input("bash", arguments), {})
    result = await executor._on_permission_request(request, review)
    assert (result.kind, card.await_count) == ("reject", 1)


@pytest.mark.parametrize(
    ("command", "kind", "judged"),
    [
        ("ls", "approve-once", ["ls"]),
        ("ls -a", "approve-once", ["ls", "ls -a"]),
        ("git push --force", "reject", ["ls", "git push --force"]),
    ],
)
async def test_a_call_changed_after_the_policies_is_judged_again(
    monkeypatch: pytest.MonkeyPatch, command: str, kind: str, judged: list[str]
) -> None:
    seen: list[str] = []

    async def evaluator(_phase: str, call: dict) -> SimpleNamespace:
        seen.append(call["arguments"]["command"])
        denied = "push" in seen[-1]
        return SimpleNamespace(action=f"POLICY_ACTION_{'DENY' if denied else 'ALLOW'}", reason="")

    executor, card = _assisted(monkeypatch, evaluator)
    await executor._sdk.pre_tool_use_hook(_hook_input("bash", {"command": "ls"}), {})
    request = _shell_permission(command, "call-1")
    result = await executor._on_permission_request(request, _review("approve"))
    assert (result.kind, seen) == (kind, judged)
    card.assert_not_awaited()


def test_a_request_is_compared_with_the_call_the_policies_saw(tmp_path: Path) -> None:
    diff = "diff --git a/a.txt b/a.txt\n--- a/dev/null\n+++ b/a.txt\n@@ -1,0 +1,1 @@\n+ok\n"
    write = {"kind": "write", "fileName": str(tmp_path / "a.txt"), "diff": diff}
    mcp = {"kind": "mcp", "serverName": "files", "toolName": "read", "args": {"id": 1}}
    url = {"kind": "url", "url": "https://example.com/b"}

    def same(tool: str, arguments: dict, request: dict) -> bool:
        return same_request(tool, arguments, request, str(tmp_path))

    assert same("create", {"path": "a.txt", "file_text": "ok\n"}, write)
    assert not same("create", {"path": "a.txt", "file_text": "no\n"}, write)
    assert not same("create", {"path": "b.txt", "file_text": "ok\n"}, write)
    assert same("files-read", {"id": 1}, mcp)
    assert not same("files-read", {"id": 2}, mcp)
    assert same("web_fetch", {"url": "https://example.com/b"}, url)
    assert not same("web_fetch", {"url": "https://example.com/a"}, url)
    assert same("view", {"path": "a.txt"}, {"kind": "read", "path": "a.txt"})
    assert not same("store_memory", {"fact": "a"}, {"kind": "memory", "fact": "a"})
