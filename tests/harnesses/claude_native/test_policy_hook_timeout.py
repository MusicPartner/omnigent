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
