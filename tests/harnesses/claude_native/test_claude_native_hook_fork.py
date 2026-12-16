"""Fork-owned policy hook tests moved out of the upstream hook test file."""

from __future__ import annotations

import io
import json
import sys
from pathlib import Path

import pytest

from omnigent.harnesses.claude_native import hook as claude_native_hook
from omnigent.harnesses.claude_native.bridge import (
    prepare_bridge_dir,
    write_active_session_id,
)
from omnigent.native import native_policy_hook, policy_allow_cache
from tests.harnesses.claude_native.test_claude_native_hook import (  # noqa: F401
    _async_policy_client,
    _trust_tmp_bridge_root,
)
from tests.native_hook_helpers import make_verdict_client


def test_evaluate_policy_relay_for_another_session_opens_no_window(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A relay still naming the previous session cannot override the active session."""
    monkeypatch.setattr("omnigent.harnesses.claude_native.bridge._TRUSTED_PARENT", tmp_path)
    monkeypatch.setattr("omnigent.harnesses.claude_native.bridge._BRIDGE_ROOT", tmp_path / "root")
    monkeypatch.setattr(
        native_policy_hook.httpx,
        "AsyncClient",
        _async_policy_client(
            make_verdict_client({"result": "POLICY_ACTION_ALLOW", "allow_cache_seconds": 60.0})
        ),
    )
    bridge_dir = prepare_bridge_dir("conv_abc", bridge_id="bridge_relay", workspace=tmp_path)
    write_active_session_id(bridge_dir, "conv_new")
    (bridge_dir / "tool_relay.json").write_text(
        json.dumps({"url": "http://127.0.0.1:9", "token": "t", "session_id": "conv_old"}),
        encoding="utf-8",
    )
    payload = {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {}}
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))

    assert claude_native_hook.main(["evaluate-policy", "--bridge-dir", str(bridge_dir)]) == 0

    assert policy_allow_cache._read_state(bridge_dir)[0] == 0


def test_older_hook_settings_with_a_day_long_timeout_still_parse(tmp_path: Path) -> None:
    # Settings written before 0.26 pass --hook-timeout-s; the deadline keeps upstream's 600 s.
    args = claude_native_hook._parse_evaluate_policy_args(
        ["--bridge-dir", str(tmp_path), "--hook-timeout-s", "86700"]
    )
    assert args.bridge_dir == str(tmp_path)
    assert claude_native_hook._CLAUDE_POLICY_HOOK_TIMEOUT_S == 600.0
