"""Windows has no debug-log capture for Claude; asking for it must not stop a launch."""

from __future__ import annotations

from pathlib import Path

import pytest

from omnigent.harnesses.claude_native import bridge, diagnostics
from omnigent.process_logging import HARNESS_STDERR_ENABLED_ENV_VAR


@pytest.mark.windows_only
def test_claude_starts_unchanged_with_log_capture_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(bridge, "_TRUSTED_PARENT", tmp_path)
    monkeypatch.setattr(bridge, "_BRIDGE_ROOT", tmp_path)
    monkeypatch.setenv(HARNESS_STDERR_ENABLED_ENV_VAR, "true")
    bridge_dir = tmp_path / "bridge"
    bridge_dir.mkdir()

    args = diagnostics.augment_claude_debug_args(["--model", "x", "--", "hello"], bridge_dir)
    follower = diagnostics.ClaudeDebugLogFollower(bridge_dir)
    follower.poll("session")
    follower.close("session")

    assert args == ["--model", "x", "--", "hello"]
    assert list(bridge_dir.iterdir()) == []
    assert follower.health_snapshot()["diagnostic_capture_state"] == "read_error"
