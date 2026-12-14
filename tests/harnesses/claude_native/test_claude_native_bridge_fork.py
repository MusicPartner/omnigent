"""Fork-owned Windows and hook-safety tests moved out of the upstream native bridge test file."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from omnigent.harnesses.claude_native import bridge as claude_native_bridge
from omnigent.harnesses.claude_native.bridge import (
    ensure_claude_workspace_trusted,
    inject_user_message,
    write_tmux_target,
)
from tests.harnesses.claude_native.test_claude_native_bridge import (  # noqa: F401
    _READY_PANE,
    _composer_pane,
    _trust_tmp_bridge_parent,
)
from tests.harnesses.claude_native.test_claude_native_bridge_windows import _redirect_home


def test_windows_framework_context_hook_uses_native_quoting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Windows framework context survives spaces without a POSIX env prefix."""
    monkeypatch.setattr(claude_native_bridge, "IS_WINDOWS", True)
    monkeypatch.setattr("omnigent.native.shell.IS_WINDOWS", True)
    bridge_dir = tmp_path / "bridge with spaces"
    python = r"C:\Program Files\Python\python.exe"
    settings = claude_native_bridge.build_hook_settings(bridge_dir, python_executable=python)
    hook = settings["hooks"]["UserPromptSubmit"][0]["hooks"][1]
    assert hook["command"] == python
    assert hook["args"] == [
        "-X",
        "utf8",
        "-I",
        "-m",
        "omnigent.harnesses.claude_native.windows_hooks",
        "--stderr",
        str(bridge_dir / claude_native_bridge.OBSERVER_HOOK_STDERR_FILE),
        "--",
        "omnigent.harnesses.claude_native.hook",
        "framework-context",
        "--bridge-dir",
        str(bridge_dir),
    ]
    assert claude_native_bridge._pin_runner_tmpdir("literal") == "literal"


def test_prompt_preparation_preserves_pending_approval_guard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """First-launch trust handling never types through a live approval wait."""
    monkeypatch.setattr(claude_native_bridge, "IS_WINDOWS", True)
    monkeypatch.setattr(claude_native_bridge, "_has_approval_wait", lambda _dir: True)
    monkeypatch.setattr(claude_native_bridge, "_capture_pane", lambda *args: _READY_PANE)
    send = Mock(side_effect=AssertionError("pending approval received a keystroke"))
    monkeypatch.setattr(claude_native_bridge, "_run_tmux", send)
    with pytest.raises(claude_native_bridge.ClaudeUserPromptPending):
        claude_native_bridge._prepare_prompt_for_injection(
            tmp_path, "/tmp/sock", "main", timeout_s=0
        )
    send.assert_not_called()
    assert not (tmp_path / claude_native_bridge._PROMPT_READY_FILE).exists()


def test_first_injection_does_not_escape_a_partially_rendered_startup_screen(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A composer-less startup frame is not an established-pane overlay."""
    monkeypatch.setattr(claude_native_bridge, "IS_WINDOWS", True)
    bridge_dir = tmp_path / "bridge"
    write_tmux_target(
        bridge_dir,
        socket_path=Path("/tmp/example/tmux.sock"),
        tmux_target="claude:0.0",
    )
    panes = ["Claude Code starting…", "Claude Code starting…", _composer_pane()]
    sent: list[str] = []
    tui = {"pane": _composer_pane()}

    def _fake_run(cmd: list[str], **kwargs: object) -> SimpleNamespace:
        del kwargs
        if "capture-pane" in cmd:
            pane = panes.pop(0) if panes else tui["pane"]
            return SimpleNamespace(returncode=0, stdout=pane, stderr="")
        sent.append(cmd[-1])
        if "paste-buffer" in cmd:
            tui["pane"] = _composer_pane("hello")
        if cmd[-1] == "Enter":
            tui["pane"] = _composer_pane()
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr("subprocess.run", _fake_run)
    monkeypatch.setattr(
        "omnigent.harnesses.claude_native.bridge._CLAUDE_READY_POLL_INTERVAL_S", 0.0
    )
    inject_user_message(bridge_dir, content="hello")

    assert "Escape" not in sent
    assert (bridge_dir / claude_native_bridge._PROMPT_READY_FILE).exists()


def test_first_injection_confirms_the_exact_workspace_trust_prompt(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The host-selected workspace gate is accepted without a blind Escape."""
    monkeypatch.setattr(claude_native_bridge, "IS_WINDOWS", True)
    bridge_dir = tmp_path / "bridge"
    write_tmux_target(
        bridge_dir,
        socket_path=Path("/tmp/example/tmux.sock"),
        tmux_target="claude:0.0",
    )
    trust = "\n".join(
        [
            "Quick safety check: Is this a project you created or one you trust?",
            "❯ No, exit",
            "  Yes, I trust this folder",
        ]
    )
    tui = {"pane": trust}
    sent: list[str] = []

    def _fake_run(cmd: list[str], **kwargs: object) -> SimpleNamespace:
        del kwargs
        if "capture-pane" in cmd:
            return SimpleNamespace(returncode=0, stdout=tui["pane"], stderr="")
        sent.append(cmd[-1])
        if cmd[-1] == "Enter" and tui["pane"] == trust:
            tui["pane"] = _composer_pane()
        elif "paste-buffer" in cmd:
            tui["pane"] = _composer_pane("hello")
        elif cmd[-1] == "Enter":
            tui["pane"] = _composer_pane()
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr("subprocess.run", _fake_run)
    monkeypatch.setattr(
        "omnigent.harnesses.claude_native.bridge._CLAUDE_READY_POLL_INTERVAL_S", 0.0
    )
    inject_user_message(bridge_dir, content="hello")

    assert sent[:2] == ["Down", "Enter"]
    assert "Escape" not in sent


def test_ensure_trusted_updates_claude_windows_key_only(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A legacy backslash key must not hide Claude's untrusted forward-slash key."""
    config_path = _redirect_home(monkeypatch, tmp_path / "home")
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    native_key = str(workspace.resolve())
    claude_key = workspace.resolve().as_posix()
    assert native_key != claude_key
    legacy_project = {"hasTrustDialogAccepted": True, "lastSessionId": "legacy-session"}
    other_project = {"hasTrustDialogAccepted": False}
    config_path.write_text(
        json.dumps(
            {
                "hasCompletedOnboarding": True,
                "projects": {
                    native_key: legacy_project,
                    claude_key: {"hasTrustDialogAccepted": False, "lastSessionId": "session"},
                    "D:/other-workspace": other_project,
                },
            }
        )
    )

    ensure_claude_workspace_trusted(workspace)

    projects = json.loads(config_path.read_text())["projects"]
    assert projects[claude_key] == {
        "hasTrustDialogAccepted": True,
        "lastSessionId": "session",
    }
    assert projects[native_key] == legacy_project
    assert projects["D:/other-workspace"] == other_project
    assert set(projects) == {native_key, claude_key, "D:/other-workspace"}
    before = config_path.read_bytes()
    ensure_claude_workspace_trusted(workspace)
    assert config_path.read_bytes() == before


def test_ensure_trusted_preserves_posix_backslash_in_workspace_name(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Only Windows path separators become forward slashes in Claude's key."""
    config_path = _redirect_home(monkeypatch, tmp_path / "home")
    workspace = tmp_path / "work\\space"
    workspace.mkdir()

    ensure_claude_workspace_trusted(workspace)

    projects = json.loads(config_path.read_text())["projects"]
    assert projects == {str(workspace.resolve()): {"hasTrustDialogAccepted": True}}


def test_tmux_commands_decode_utf8_output_on_windows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Decode psmux's UTF-8 box drawing output independently of the locale."""
    calls: list[dict[str, Any]] = []

    def fake_run(cmd: list[str], **kwargs: Any) -> SimpleNamespace:
        calls.append(kwargs)
        stdout = "1 0\n" if "display-message" in cmd else "────────────────\n0\n"
        return SimpleNamespace(returncode=0, stdout=stdout, stderr="")

    monkeypatch.setattr("subprocess.run", fake_run)

    claude_native_bridge._run_tmux("/tmp/sock", "send-keys", "Enter")
    assert "────────────────" in claude_native_bridge._capture_pane("/tmp/sock", "main")
    assert claude_native_bridge._claude_pane_state("/tmp/sock", "main").alive is False

    assert len(calls) == 3
    assert all(call["encoding"] == "utf-8" for call in calls)
    assert all(call["errors"] == "replace" for call in calls)
