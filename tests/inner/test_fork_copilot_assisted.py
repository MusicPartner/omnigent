"""Copilot runtime permission modes and host policy boundaries."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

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
