"""The subagent route hook reaches Claude Code as an exec-form command on Windows."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from omnigent._platform import IS_WINDOWS
from omnigent.harnesses.claude_native.bridge import build_hook_settings, prepare_bridge_dir
from omnigent.inner.hook_scripts.subagent_router import HOOK_TIMEOUT_S

pytestmark = pytest.mark.skipif(not IS_WINDOWS, reason="exec-form hook commands are Windows-only")

_ROUTER_MODULE = "omnigent.inner.hook_scripts.claude_router_hook"


def _router_hooks(settings: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        hook
        for entry in settings["hooks"].get("PreToolUse", [])
        for hook in entry["hooks"]
        if _ROUTER_MODULE in hook.get("args", [])
    ]


def test_route_hook_runs_the_router_module_with_bridge_and_router_dirs(tmp_path: Path) -> None:
    bridge_dir = prepare_bridge_dir("conv_abc", bridge_id="bridge_test", workspace=tmp_path)
    settings = build_hook_settings(bridge_dir, subagent_router_dir=bridge_dir)

    (hook,) = _router_hooks(settings)

    assert hook["type"] == "command"
    # The program is the interpreter alone: no shell parses the command, so no quoting applies.
    assert Path(hook["command"]).is_file()
    args = hook["args"]
    assert args[args.index("-m") + 1] == _ROUTER_MODULE
    assert args[args.index("--bridge-dir") + 1] == str(bridge_dir)
    assert args[args.index("--router-dir") + 1] == str(bridge_dir)
    assert hook["timeout"] >= HOOK_TIMEOUT_S


def test_route_hook_is_absent_when_routing_is_off(tmp_path: Path) -> None:
    bridge_dir = prepare_bridge_dir("conv_abc", bridge_id="bridge_test", workspace=tmp_path)

    assert _router_hooks(build_hook_settings(bridge_dir)) == []
