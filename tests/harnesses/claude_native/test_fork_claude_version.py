"""A terminal start asks Claude Code for its version once, and waits long only for a new one."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from omnigent._fork import claude_skill_shell
from omnigent.harnesses.claude_native import bridge, caller_settings
from omnigent.onboarding import harness_install
from tests._helpers.mcp_disabled_servers import isolate_claude_settings
from tests.harnesses.claude_native.test_caller_settings import _instance, validator  # noqa: F401

pytestmark = pytest.mark.usefixtures("validator")


@pytest.fixture(autouse=True)
def no_earlier_answers(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(claude_skill_shell, "_answers", {}, raising=False)
    monkeypatch.setattr(claude_skill_shell, "_asked", set(), raising=False)
    harness_install.invalidate_harness_probe_caches()


class Program:
    """A ``claude`` program file that counts the questions; it is silent without a version."""

    def __init__(self, path: Path, version: str | None) -> None:
        self.path, self.version, self.asked = path, version, 0
        self.seconds, self.waits = 0.0, []
        self.answered = threading.Event()
        path.write_bytes(b"\x7fELF")

    def run(self, args: list[str], *, timeout: float, **_options: object) -> object:
        assert args == [str(self.path), "--version"]
        self.asked += 1
        self.waits.append(timeout)
        if self.version is None or timeout < self.seconds:
            raise subprocess.TimeoutExpired(args, timeout)
        self.answered.set()
        return subprocess.CompletedProcess(args, 0, f"{self.version} (Claude Code)\n", "")


def _program(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, version: str | None, name: str = "claude"
) -> Program:
    program = Program(tmp_path / name, version)
    monkeypatch.setattr(
        "omnigent._platform.resolve_cli_binary", lambda _name, **_options: str(program.path)
    )
    monkeypatch.setattr(harness_install, "run_isolated", program.run)
    return program


async def _start(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, number: int = 0) -> dict:
    """Prepare one terminal start; return the settings that its Claude Code gets."""
    isolate_claude_settings(monkeypatch, tmp_path / "config")
    project = tmp_path / "project"
    project.mkdir(exist_ok=True)
    servers = {"mcpServers": {"omnigent_x": {"command": "x"}}}
    (project / ".mcp.json").write_text(json.dumps(servers), "utf-8")
    bridge_dir = bridge.prepare_bridge_dir(
        f"conv_{number}", bridge_id=f"bridge_{number}", workspace=project
    )
    bridge.augment_claude_args((), bridge_dir=bridge_dir, ap_server_url="http://127.0.0.1:9")
    instance = _instance(project, [], name=f"terminal-{number}")
    await caller_settings.prepare_claude_caller_settings(
        instance, bridge_dir=bridge_dir, args_start=0, selected_command="claude"
    )
    return json.loads((bridge_dir / bridge._INVOCATION_SETTINGS_FILE).read_text("utf-8"))


def _assert_protected_as_unknown(settings: dict) -> None:
    assert "PreSkillShellCommand" not in settings["hooks"]
    assert settings["disableSkillShellExecution"] is True
    assert {"serverName": "omnigent_x"} in settings["deniedMcpServers"]


@pytest.mark.asyncio
async def test_an_unchanged_program_file_is_asked_once(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    program = _program(monkeypatch, tmp_path, "2.1.332")

    settings = await _start(monkeypatch, tmp_path)

    assert program.asked == 1
    assert "PreSkillShellCommand" in settings["hooks"]
    assert "disableSkillShellExecution" not in settings
    assert not settings.get("deniedMcpServers")

    # Upstream forgets an answer after a minute.
    harness_install.invalidate_harness_probe_caches()
    await _start(monkeypatch, tmp_path, 1)
    assert program.asked == 1

    program.version = "2.1.250"
    program.path.write_bytes(b"\x7fELF, another version")
    _assert_protected_as_unknown(await _start(monkeypatch, tmp_path, 2))
    assert program.asked == 2


@pytest.mark.asyncio
async def test_a_silent_program_is_asked_once_per_start_and_counts_as_unknown(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    program = _program(monkeypatch, tmp_path, None)

    _assert_protected_as_unknown(await _start(monkeypatch, tmp_path))
    assert program.asked == 1
    await _start(monkeypatch, tmp_path, 1)
    assert program.asked == 1

    # It may only have been slow: a start after a minute asks again.
    [(file, (_version, until))] = claude_skill_shell._answers.items()
    assert 0 < until - time.monotonic() <= 60
    claude_skill_shell._answers[file] = (None, time.monotonic())
    program.version = "2.1.332"
    settings = await _start(monkeypatch, tmp_path, 2)
    assert program.asked == 2
    assert "PreSkillShellCommand" in settings["hooks"]


@pytest.mark.parametrize(
    ("name", "content"),
    [("claude.cmd", b"@node cli.js"), ("claude", b"#!/bin/sh\n")],
    ids=["cmd", "shebang"],
)
def test_a_start_script_is_asked_again_as_an_update_does_not_change_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, name: str, content: bytes
) -> None:
    program = _program(monkeypatch, tmp_path, "2.1.250", name)
    program.path.write_bytes(content)
    assert claude_skill_shell.claude_version(str(program.path)) == "2.1.250"

    program.version = "2.1.332"
    harness_install.invalidate_harness_probe_caches()

    assert claude_skill_shell.claude_version(str(program.path)) == "2.1.332"


@pytest.mark.asyncio
async def test_the_first_run_after_an_update_is_waited_for(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    program = _program(monkeypatch, tmp_path, "2.1.332")
    program.seconds = 12

    settings = await _start(monkeypatch, tmp_path)

    assert "PreSkillShellCommand" in settings["hooks"]
    program.path.write_bytes(b"\x7fELF, the next version")
    assert "PreSkillShellCommand" in (await _start(monkeypatch, tmp_path, 1))["hooks"]
    assert program.waits == [15, 15]


def test_a_program_that_has_had_its_long_wait_gets_the_short_one(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    silent = _program(monkeypatch, tmp_path, None)
    assert claude_skill_shell.claude_version(str(silent.path)) is None
    [(file, _answer)] = claude_skill_shell._answers.items()
    claude_skill_shell._answers[file] = (None, time.monotonic())
    assert claude_skill_shell.claude_version(str(silent.path)) is None

    # A start script is asked again each time, as one that answers.
    script = _program(monkeypatch, tmp_path, "2.1.332", "claude.cmd")
    script.path.write_bytes(b"@node cli.js")
    for _ in range(2):
        assert claude_skill_shell.claude_version(str(script.path)) == "2.1.332"
        harness_install.invalidate_harness_probe_caches()

    assert silent.waits == [15, 2]
    assert script.waits == [15, 2]


@pytest.mark.asyncio
async def test_a_runner_asks_for_the_version_while_it_starts_claude(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from omnigent.runner.native import orchestration

    program = _program(monkeypatch, tmp_path, "2.1.332")
    seen = []

    async def rest_of_the_start(ctx: object) -> str:
        # The answer arrives without anything here having asked for it.
        seen.append(await asyncio.to_thread(program.answered.wait, 30))
        return f"started {ctx}"

    launch = claude_skill_shell._ask_beside_the_start(rest_of_the_start, orchestration)

    assert await launch("claude") == "started claude"
    assert seen == [True]
    assert claude_skill_shell.claude_version(str(program.path)) == "2.1.332"
    assert program.asked == 1


@pytest.mark.asyncio
async def test_a_start_stops_waiting_for_a_program_that_does_not_answer(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # The long first wait, cut short for the test.
    assert 12 <= claude_skill_shell._FIRST_ANSWER_TIMEOUT_S <= 15
    assert claude_skill_shell._ANSWER_TIMEOUT_S <= 2
    monkeypatch.setattr(claude_skill_shell, "_FIRST_ANSWER_TIMEOUT_S", 2.0)
    calls = tmp_path / "calls.txt"
    if os.name == "nt":
        stand_in = tmp_path / "claude.cmd"
        stand_in.write_text(
            f'@echo %*>>"{calls}"\n@"{sys.executable}" -c "import time; time.sleep(600)"\n'
        )
    else:
        stand_in = tmp_path / "claude"
        stand_in.write_text(f'#!/bin/sh\necho "$*" >> "{calls}"\nexec sleep 600\n')
        stand_in.chmod(0o755)
    monkeypatch.setattr(
        "omnigent._platform.resolve_cli_binary", lambda _name, **_options: str(stand_in)
    )

    begun = time.monotonic()
    settings = await _start(monkeypatch, tmp_path)
    waited = time.monotonic() - begun

    _assert_protected_as_unknown(settings)
    assert calls.read_text().split() == ["--version"]
    assert waited < 10
