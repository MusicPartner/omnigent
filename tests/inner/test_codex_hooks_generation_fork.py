"""Fork-owned Codex policy hook generation tests."""

from __future__ import annotations

from pathlib import Path

import pytest

from omnigent.inner import codex_sdk_policy_hook
from omnigent.inner.codex_executor import (
    CODEX_ROUTER_DIR_ENV_VAR,
    CODEX_ROUTER_SESSION_ID_ENV_VAR,
)
from tests.inner.test_codex_hooks_generation import (
    _USER_HOOKS,
    _start_app_server,
)


class _PolicyOwner:
    async def _policy_evaluator(self, phase: str, data: dict[str, object]) -> object:
        raise AssertionError("not evaluated at launch")


@pytest.mark.usefixtures("mock_codex_session_home")
@pytest.mark.parametrize("routing", [False, True])
def test_a_policy_governed_session_gates_codex_tools_before_other_hooks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, routing: bool
) -> None:
    bridge = tmp_path / "bridge"
    bridge.mkdir()
    env = (
        {CODEX_ROUTER_DIR_ENV_VAR: str(bridge), CODEX_ROUTER_SESSION_ID_ENV_VAR: "conv_abc"}
        if routing
        else {}
    )

    _argv, home = _start_app_server(tmp_path, monkeypatch, env=env, policy_owner=_PolicyOwner())

    assert not home.is_symlink
    assert home.payload is not None
    pre_tool_use = home.payload["hooks"]["PreToolUse"]
    matchers = [entry.get("matcher") for entry in pre_tool_use]
    assert matchers == ([None, r".*spawn_agent", None] if routing else [None, None])
    policy_hook = pre_tool_use[0]["hooks"][0]
    assert f"-I -m {codex_sdk_policy_hook.HOOK_MODULE} evaluate-policy" in policy_hook["command"]
    assert policy_hook["timeout"] == codex_sdk_policy_hook.HOOK_TIMEOUT_SECONDS
    assert pre_tool_use[-1] == _USER_HOOKS["hooks"]["PreToolUse"][0]
    assert home.payload["hooks"]["Stop"] == _USER_HOOKS["hooks"]["Stop"]


@pytest.mark.usefixtures("mock_codex_session_home")
def test_a_codex_cli_without_hook_trust_gets_no_policy_hook(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _argv, home = _start_app_server(
        tmp_path, monkeypatch, env={}, codex_version="0.128.0", policy_owner=_PolicyOwner()
    )

    assert home.payload == _USER_HOOKS
