"""Windows trust keys for a Claude terminal launched through ``env -C``.

The upstream ``env_chdir`` seeding tests are POSIX-only in
``tests/_fork_platform_markers.py``: they expect the trust key as ``str(resolve())``,
while Claude Code's ``projects`` map on Windows uses ``resolve().as_posix()``.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from omnigent.harnesses.claude_native.bridge import ensure_claude_workspace_trusted
from omnigent.harnesses.claude_native.main import build_native_claude_terminal_env
from omnigent.inner.datamodel import TerminalEnvSpec
from omnigent.runner.native import orchestration


def test_env_chdir_launch_trusts_the_cwd_under_its_forward_slash_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The config dir from ``env CLAUDE_CONFIG_DIR=`` is the one trust is written to."""
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    launch_cwd = tmp_path / "workspace" / "sub"
    launch_cwd.mkdir(parents=True)
    config_dir = tmp_path / "claude-config"
    spec = TerminalEnvSpec(
        command="env",
        args=["-C", str(launch_cwd), f"CLAUDE_CONFIG_DIR={config_dir}", "claude"],
    )

    env = orchestration._claude_terminal_launch_env(spec)
    ensure_claude_workspace_trusted(launch_cwd, env)

    assert env["CLAUDE_CONFIG_DIR"] == str(config_dir)
    data = json.loads((config_dir / ".claude.json").read_text(encoding="utf-8"))
    project = data["projects"][launch_cwd.resolve().as_posix()]
    assert project["hasTrustDialogAccepted"] is True


def _git_bash() -> str | None:
    found = shutil.which(
        "bash", path=os.pathsep.join([r"C:\Program Files\Git\bin", os.environ.get("PATH", "")])
    )
    return None if found is None or "system32" in found.lower() else found


def test_tool_env_file_unsets_psmux_tmux_in_git_bash(monkeypatch: pytest.MonkeyPatch) -> None:
    """psmux exports TMUX and TMUX_PANE into panes; Claude's Git Bash commands must not."""
    bash = _git_bash()
    if bash is None:
        pytest.skip("Git Bash is not installed")
    monkeypatch.delenv("CLAUDE_ENV_FILE", raising=False)
    env_file = build_native_claude_terminal_env(None)["CLAUDE_ENV_FILE"]

    result = subprocess.run(
        [bash, "-c", f". '{env_file}'; echo \"${{TMUX-unset}} ${{TMUX_PANE-unset}}\""],
        env={**os.environ, "TMUX": "/tmp/psmux-1/default,1,0", "TMUX_PANE": "%1"},
        capture_output=True,
        text=True,
        check=True,
    )

    assert result.stdout.strip() == "unset unset"
