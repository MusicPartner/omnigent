"""Fork-owned Codex policy hook generation tests."""

from __future__ import annotations

import shlex
from pathlib import Path

import pytest

from omnigent.inner import codex_sdk_policy_hook
from omnigent.inner.codex_executor import (
    CODEX_ROUTER_DIR_ENV_VAR,
    CODEX_ROUTER_SESSION_ID_ENV_VAR,
    codex_router_hooks_settings,
)
from omnigent.inner.hook_scripts.subagent_router import REQUEST_TIMEOUT_S
from tests.inner import test_codex_hooks_generation as upstream
from tests.inner.test_codex_hooks_generation import (
    _USER_HOOKS,
    _start_app_server,
)


class _PolicyOwner:
    async def _policy_evaluator(self, phase: str, data: dict[str, object]) -> object:
        raise AssertionError("not evaluated at launch")


def _start_policy_governed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    env: dict[str, str],
    codex_version: str = "0.145.0",
) -> tuple[tuple[str, ...], upstream._HomeSnapshot]:
    """``_start_app_server`` for a session whose executor evaluates policies."""
    session_class = upstream._CodexAppServerSession

    def governed(**kwargs: object) -> object:
        session = session_class(**kwargs)
        codex_sdk_policy_hook.attach_policy_owner(session, _PolicyOwner())
        return session

    monkeypatch.setattr(codex_sdk_policy_hook, "_VERSION_CACHE", {})
    monkeypatch.setattr(upstream, "_CodexAppServerSession", governed)
    return _start_app_server(tmp_path, monkeypatch, env=env, codex_version=codex_version)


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

    _argv, home = _start_policy_governed(tmp_path, monkeypatch, env=env)

    assert not home.is_symlink
    assert home.payload is not None
    pre_tool_use = home.payload["hooks"]["PreToolUse"]
    matchers = [entry.get("matcher") for entry in pre_tool_use]
    assert matchers == ([None, r".*spawn_agent", None] if routing else [None, None])
    policy_hook = pre_tool_use[0]["hooks"][0]
    assert f"-I -m {codex_sdk_policy_hook.HOOK_MODULE} evaluate-policy" in policy_hook["command"]
    assert policy_hook["timeout"] == codex_sdk_policy_hook.HOOK_TIMEOUT_SECONDS
    assert policy_hook["onFailure"] == "block"
    assert pre_tool_use[-1] == _USER_HOOKS["hooks"]["PreToolUse"][0]
    assert home.payload["hooks"]["Stop"] == _USER_HOOKS["hooks"]["Stop"]


@pytest.mark.usefixtures("mock_codex_session_home")
def test_a_codex_cli_without_hook_trust_gets_no_policy_hook(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _argv, home = _start_policy_governed(tmp_path, monkeypatch, env={}, codex_version="0.128.0")

    assert home.payload == _USER_HOOKS


@pytest.mark.usefixtures("mock_codex_session_home")
@pytest.mark.parametrize("may_symlink", [True, False])
def test_an_unrouted_session_reads_the_users_hooks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, may_symlink: bool
) -> None:
    """With or without symlink rights, codex reads the user's own hooks."""
    if not may_symlink:

        def denied(*_args: object, **_kwargs: object) -> None:
            raise OSError("symlink creation is not permitted")

        monkeypatch.setattr(Path, "symlink_to", denied)

    _argv, home = _start_app_server(tmp_path, monkeypatch, env={})

    assert home.payload == _USER_HOOKS
    if not may_symlink:
        assert not home.is_symlink


def test_router_hooks_settings_registers_the_pretooluse_gate(tmp_path: Path) -> None:
    payload = codex_router_hooks_settings(
        tmp_path / "bridge",
        session_id="conv_abc",
        python_executable="/usr/bin/python3",
    )

    hooks = payload["hooks"]
    assert set(hooks) == {"PreToolUse"}
    (pre_entry,) = hooks["PreToolUse"]
    # Regex, never the flattened literal ``collaborationspawn_agent``.
    assert pre_entry["matcher"] == r".*spawn_agent"
    (pre_hook,) = pre_entry["hooks"]
    assert pre_hook["type"] == "command"
    # Codex's kill is the outermost bound: just above the hook's own budget.
    assert pre_hook["timeout"] > REQUEST_TIMEOUT_S
    assert pre_hook["timeout"] < 2 * REQUEST_TIMEOUT_S
    command_argv = shlex.split(pre_hook["command"])
    assert "route-subagent" in command_argv
    assert command_argv[command_argv.index("--session-id") + 1] == "conv_abc"
    assert command_argv[command_argv.index("--harness") + 1] == "codex"
    assert command_argv[command_argv.index("--bridge-dir") + 1] == (tmp_path / "bridge").as_posix()
