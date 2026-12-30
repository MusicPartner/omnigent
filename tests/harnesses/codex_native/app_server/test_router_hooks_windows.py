"""Fork-owned tests for test_router_hooks, kept out of the upstream test file."""

from __future__ import annotations

import shlex
from pathlib import Path

import pytest

from omnigent.inner.codex_executor import codex_router_hooks_settings
from omnigent.inner.hook_scripts.subagent_router import REQUEST_TIMEOUT_S


def _policy_hook_command(monkeypatch: pytest.MonkeyPatch) -> str:
    from omnigent.harnesses.codex_native.app_server import _codex_policy_hook_command
    from omnigent.native import shell as native_shell

    monkeypatch.setattr(native_shell, "IS_WINDOWS", True)
    return _codex_policy_hook_command(
        Path(r"C:\Users\test\Omnigent Native\bridge"),
        r"C:\Program Files\Python312\python.exe",
    )


def test_policy_hook_command_uses_short_paths_without_quotes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Codex runs hooks in PowerShell, which rejects a quoted program followed by arguments."""
    from omnigent.inner import codex_windows_env

    short_names = {"Program Files": "PROGRA~1", "Omnigent Native": "OMNIGE~1"}

    def short_path(path: str) -> str:
        for long_name, short_name in short_names.items():
            path = path.replace(long_name, short_name)
        return path

    monkeypatch.setattr(codex_windows_env, "_short_path", short_path)

    command = _policy_hook_command(monkeypatch)

    assert '"' not in command and "'" not in command
    assert command.startswith("C:/PROGRA~1/Python312/python.exe -X utf8 -I -m ")
    assert command.endswith("evaluate-policy --bridge-dir C:/Users/test/OMNIGE~1/bridge")


def test_policy_hook_command_falls_back_to_the_powershell_call_operator(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from omnigent.inner import codex_windows_env

    monkeypatch.setattr(codex_windows_env, "_short_path", lambda path: None)

    command = _policy_hook_command(monkeypatch)

    assert command.startswith("& 'C:/Program Files/Python312/python.exe' '-X' 'utf8' '-I'")
    assert "'C:/Users/test/Omnigent Native/bridge'" in command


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
