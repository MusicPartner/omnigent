"""Leaving native Copilot with /exit ends the session normally; a crash or a kill fails it."""

from __future__ import annotations

import asyncio
import shutil
import sys
import uuid
from pathlib import Path
from typing import Any

import pytest

from omnigent._fork import copilot_native_launch
from omnigent.harnesses.copilot_native import bridge
from omnigent.inner.datamodel import TerminalEnvSpec
from omnigent.runner import create_runner_app
from omnigent.runner.app import _session_event_queues_ref
from omnigent.runner.resource_registry import TerminalExitEvent, TerminalLifecycle
from omnigent.terminals.psmux import PsmuxTerminalInstance
from tests.runner.conftest import _FakeProcessManager
from tests.runner.helpers import NullServerClient
from tests.runner.test_app_sessions_native_events_lifecycle import (
    _drain_session_event_queue,
    _ScriptedHarnessClient,
)

# What Copilot 1.0.129 leaves on the screen after /exit.
_SUMMARY = (
    "╭─╮╭─╮   Changes    +0 -0\n"
    "╰─╯╰─╯   Duration   27s\n"
    "█ ▘▝ █   Resume     copilot --resume=69df4c35-ba91-46c0-bf88-074151055e30\n"
)
# With several sessions in one run, the lines are numbered.
_NUMBERED_SUMMARY = _SUMMARY.replace("copilot --resume=", "1) copilot --resume=")
# A screen that only talks about resuming.
_NO_SUMMARY = "Type copilot --resume to pick a session.\n"


@pytest.mark.parametrize(
    ("terminal_name", "exit_status", "last_output", "normal_end"),
    [
        ("copilot", 0, _SUMMARY, True),
        ("copilot", 0, _NUMBERED_SUMMARY, True),
        ("copilot", 0, _NO_SUMMARY, False),
        ("copilot", 0, None, False),
        ("copilot", 15, _SUMMARY, False),
        ("copilot", 15, None, False),
        ("copilot", None, _SUMMARY, False),
        ("pi", 0, _SUMMARY, False),
    ],
    ids=[
        "left",
        "left-numbered",
        "no-summary",
        "no-screen",
        "crashed",
        "killed",
        "unknown",
        "other-terminal",
    ],
)
async def test_only_a_person_leaving_copilot_is_a_normal_end(
    terminal_name: str, exit_status: int | None, last_output: str | None, normal_end: bool
) -> None:
    conv_id = uuid.uuid4().hex
    processes = _FakeProcessManager(_ScriptedHarnessClient([]))
    processes._sessions.add(conv_id)
    app = create_runner_app(
        process_manager=processes,  # type: ignore[arg-type]
        server_client=NullServerClient(),  # type: ignore[arg-type]
    )
    publish_exit = app.state.session_resource_registry._terminal_exit_publisher
    events: list[dict[str, Any]] = []
    try:
        publish_exit(
            TerminalExitEvent(
                session_id=conv_id,
                terminal_id=f"terminal_{terminal_name}_main",
                terminal_name=terminal_name,
                session_key="main",
                lifecycle=TerminalLifecycle.REQUIRED,
                exit_status=exit_status,
                last_output=last_output,
            )
        )
        for _ in range(1000):
            events.extend(_drain_session_event_queue(_session_event_queues_ref.get(conv_id)))
            if processes.released:
                break
            await asyncio.sleep(0)
    finally:
        _session_event_queues_ref.pop(conv_id, None)

    statuses = [event["status"] for event in events if event.get("type") == "session.status"]
    assert statuses == (["idle"] if normal_end else ["failed"])
    # Either way the harness goes, so the next message starts Copilot again.
    assert processes.released == [conv_id]


def test_the_copilot_pane_stays_after_the_program_ends() -> None:
    token = copilot_native_launch.current_launch.set(copilot_native_launch.NativeLaunch({}))
    try:
        spec = copilot_native_launch._composed("conv", TerminalEnvSpec(command="copilot"))
    finally:
        copilot_native_launch.current_launch.reset(token)
    assert spec.keep_alive_after_exit is True


@pytest.mark.skipif(sys.platform != "win32", reason="native Windows psmux test")
@pytest.mark.skipif(shutil.which("psmux") is None, reason="psmux not installed")
async def test_a_kept_pane_of_an_ended_program_takes_no_message(tmp_path: Path) -> None:
    release = tmp_path / "release"
    instance = PsmuxTerminalInstance(
        name="copilot",
        session_key="main",
        socket_path=tmp_path / "sock",
        private_dir=tmp_path,
        command=sys.executable,
        args=[
            "-I",
            "-c",
            "import os,sys,time\nwhile not os.path.exists(sys.argv[1]): time.sleep(0.1)",
            str(release),
        ],
        keep_alive_after_exit=True,
    )
    target = (str(instance.socket_path), instance.tmux_target)
    try:
        await instance.launch(cwd=tmp_path)
        assert await asyncio.to_thread(bridge._session_alive, *target) is True
        release.touch()
        for _ in range(100):
            if not await asyncio.to_thread(bridge._session_alive, *target):
                break
            await asyncio.sleep(0.1)
        # The session is still there for tmux; its program is not.
        await instance._tmux("has-session", "-t", instance.tmux_target)
        assert await asyncio.to_thread(bridge._session_alive, *target) is False
    finally:
        await instance.close()
