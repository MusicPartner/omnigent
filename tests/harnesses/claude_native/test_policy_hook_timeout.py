"""Fork-owned tests: Claude evaluate-policy hooks outlast an unanswered policy ASK."""

from __future__ import annotations

from pathlib import Path

import pytest

import omnigent.cli  # noqa: F401  (installs the fork patches)
from omnigent.harnesses.claude_native import bridge
from omnigent.harnesses.claude_native.policy_hook_timeout import (
    POLICY_HOOK_TIMEOUT_S,
    with_policy_hook_timeouts,
)


def _policy_hooks(settings: dict[str, object]) -> list[dict[str, object]]:
    found = []
    for event in ("PreToolUse", "UserPromptSubmit"):
        for group in settings["hooks"].get(event, []):  # type: ignore[union-attr]
            for hook in group["hooks"]:
                text = " ".join([str(hook.get("command", "")), *map(str, hook.get("args", []))])
                if "evaluate-policy" in text:
                    found.append(hook)
    return found


@pytest.mark.parametrize("windows", [False, True])
def test_built_policy_hooks_wait_as_long_as_the_policy(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, windows: bool
) -> None:
    monkeypatch.setattr(bridge, "IS_WINDOWS", windows)

    bridge_dir = bridge.prepare_bridge_dir(
        "conv_timeout", bridge_id=f"bridge_timeout_{windows}", workspace=tmp_path
    )
    settings = bridge.build_hook_settings(
        bridge_dir, python_executable="python", ap_server_url="http://127.0.0.1:9"
    )

    hooks = _policy_hooks(settings)
    assert {"PreToolUse", "UserPromptSubmit"} <= {
        event
        for event in ("PreToolUse", "UserPromptSubmit")
        for group in settings["hooks"].get(event, [])
        for hook in group["hooks"]
        if hook in hooks
    }
    assert hooks and all(hook["timeout"] == POLICY_HOOK_TIMEOUT_S for hook in hooks)


def test_other_hooks_and_explicit_timeouts_are_left_alone() -> None:
    settings = {
        "hooks": {
            "PreToolUse": [
                {"hooks": [{"type": "command", "command": "x evaluate-policy", "timeout": 5}]},
                {"hooks": [{"type": "command", "command": "observe-tool"}]},
            ]
        }
    }

    with_policy_hook_timeouts(settings)

    first, second = (group["hooks"][0] for group in settings["hooks"]["PreToolUse"])
    assert first["timeout"] == 5 and "timeout" not in second


_GATE_EVENTS = ("PreToolUse", "PermissionRequest", "UserPromptSubmit")


@pytest.mark.parametrize("turn_routing", [False, True])
def test_every_generated_gate_hook_is_rewritten_to_argv_on_windows(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, turn_routing: bool
) -> None:
    monkeypatch.setattr(bridge, "IS_WINDOWS", True)
    bridge_dir = bridge.prepare_bridge_dir(
        "conv_gate", bridge_id=f"bridge_gate_{turn_routing}", workspace=tmp_path
    )
    kwargs = {"turn_routing": turn_routing} if turn_routing else {}
    settings = bridge.build_hook_settings(
        bridge_dir, python_executable="python", ap_server_url="http://127.0.0.1:9", **kwargs
    )

    gate_hooks = [
        hook
        for event in _GATE_EVENTS
        for group in settings["hooks"].get(event, [])
        for hook in group["hooks"]
        if hook.get("type") == "command"
    ]
    assert gate_hooks and all("args" in hook for hook in gate_hooks)


def test_unconvertible_gate_hook_fails_closed_but_observer_only_warns(
    caplog: pytest.LogCaptureFixture, tmp_path: Path
) -> None:
    from omnigent.harnesses.claude_native.windows_hooks import windows_hook_settings

    posix_only = {"type": "command", "command": "curl -s http://example.test/hook | sh"}
    for event in _GATE_EVENTS:
        settings = {"hooks": {event: [{"hooks": [dict(posix_only)]}]}}
        with pytest.raises(RuntimeError, match=event):
            windows_hook_settings(settings, python="python", bridge_dir=tmp_path)

    observer = {"hooks": {"PostToolUse": [{"hooks": [dict(posix_only)]}]}}
    with caplog.at_level("WARNING"):
        result = windows_hook_settings(observer, python="python", bridge_dir=tmp_path)
    assert result["hooks"]["PostToolUse"][0]["hooks"][0] == posix_only
    assert "No Windows rewrite" in caplog.text


def test_one_deadline_is_derived_from_the_hook_timeout(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Hook timeout, curl wait, relay and Python fallback share the fork's timeout."""
    from omnigent.native.native_policy_hook import POLICY_HOOK_DEADLINE_MARGIN_S

    monkeypatch.setattr(bridge, "IS_WINDOWS", False)
    assert bridge._CLAUDE_POLICY_HOOK_TIMEOUT_S == POLICY_HOOK_TIMEOUT_S
    bridge_dir = bridge.prepare_bridge_dir(
        "conv_deadline", bridge_id="bridge_deadline", workspace=tmp_path
    )
    settings = bridge.build_hook_settings(
        bridge_dir, python_executable="python", ap_server_url="http://127.0.0.1:9"
    )

    command = _policy_hooks(settings)[0]["command"]
    wait = int(POLICY_HOOK_TIMEOUT_S - POLICY_HOOK_DEADLINE_MARGIN_S)
    assert f"--max-time {wait} " in command
    assert wait == 86640, "an ASK can wait about a day before the hook answers"


def test_slow_answer_is_inside_the_deadline_and_a_late_one_is_not(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from omnigent.native import native_policy_hook as policy

    now = 1_000_000.0
    monkeypatch.setattr(policy.time, "time", lambda: now)
    monkeypatch.setattr(policy.time, "monotonic", lambda: 0.0)

    def remaining(waited_s: float) -> float:
        deadline = policy.policy_hook_deadline(
            bridge._CLAUDE_POLICY_HOOK_TIMEOUT_S, now - waited_s
        )
        return deadline - 0.0

    assert remaining(0) == 86640
    # Ten minutes and an hour into the wait, the deadline is still far away.
    assert remaining(600) == 86040
    assert remaining(3600) == 83040
    # Past the hook timeout the deadline is already over.
    assert remaining(90000) == 0.0


def test_claude_side_timeout_outlasts_the_hook_client_wait() -> None:
    from omnigent.harnesses.claude_native import hook

    assert POLICY_HOOK_TIMEOUT_S > hook._EVALUATE_POLICY_TIMEOUT_S
