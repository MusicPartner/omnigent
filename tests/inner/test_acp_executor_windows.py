"""Fork-owned tests for acp_executor, kept out of the upstream test file.

A Windows host names a shell call through ``omnigent.inner.windows_tool_dialect``.
"""

from __future__ import annotations

import asyncio
import json
import os
import shlex
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from omnigent.inner import acp_executor
from omnigent.inner.acp_executor import AcpAgentConfig, AcpExecutor
from omnigent.inner.executor import ExecutorError, TurnComplete
from omnigent.inner.tool_event_wrappers import permission_event
from omnigent.runtime.tool_events import PolicyToolCall, tool_event_port


def _policy_call(executor: AcpExecutor, params: dict[str, object]) -> PolicyToolCall:
    """The permission request as policies and the approval card see it."""
    return tool_event_port(executor).policy_call(permission_event(executor, params))


def test_command_argv_preserves_windows_path_backslashes(monkeypatch: pytest.MonkeyPatch) -> None:
    """On Windows, ``shlex.split`` must not treat ``\\`` as an escape char.

    POSIX-mode splitting (the default) strips backslashes, turning
    ``C:\\Users\\me\\agent.py`` into ``C:Usersmeagent.py`` -- a corrupted path
    that made the real Windows agent binary/script unresolvable and the
    subprocess exit immediately (observed as "ACP subprocess closed stdout").
    """
    from omnigent import _platform

    command = r"C:\Users\me\python.exe C:\Users\me\agent.py"
    monkeypatch.setattr(_platform, "IS_WINDOWS", True)
    ex = AcpExecutor(AcpAgentConfig(command=command))
    assert ex._argv == [r"C:\Users\me\python.exe", r"C:\Users\me\agent.py"]

    # Elsewhere the upstream POSIX split is unchanged.
    monkeypatch.setattr(_platform, "IS_WINDOWS", False)
    assert AcpExecutor(AcpAgentConfig(command="agent 'two words'"))._argv == ["agent", "two words"]


@pytest.mark.parametrize(
    ("is_windows", "tool_call", "expected"),
    [
        # The Copilot CLI titles a command with the command text itself.
        (True, {"title": "Remove-Item -Recurse x", "kind": "execute"}, "PowerShell"),
        (False, {"title": "Remove-Item -Recurse x", "kind": "execute"}, "Remove-Item -Recurse x"),
        (True, {"title": "Reading x", "kind": "read"}, "Reading x"),
    ],
)
def test_execute_requests_are_named_for_the_windows_shell(
    monkeypatch: pytest.MonkeyPatch,
    is_windows: bool,
    tool_call: dict[str, str],
    expected: str,
) -> None:
    from omnigent import _platform

    monkeypatch.setattr(_platform, "IS_WINDOWS", is_windows)
    ex = AcpExecutor(AcpAgentConfig(command="x"))
    raw_input = {"command": "Remove-Item -Recurse x"}

    call = _policy_call(ex, {"toolCall": {**tool_call, "rawInput": raw_input}})

    assert (call.name, call.arguments) == (expected, raw_input)


def test_a_recursive_delete_from_an_acp_agent_is_denied(monkeypatch: pytest.MonkeyPatch) -> None:
    from omnigent import _platform
    from omnigent.policies.builtins.orchestration import blast_radius

    monkeypatch.setattr(_platform, "IS_WINDOWS", True)
    ex = AcpExecutor(AcpAgentConfig(command="x"))
    command = "Remove-Item -Recurse -Force C:\\"
    call = _policy_call(
        ex, {"toolCall": {"title": command, "kind": "execute", "rawInput": {"command": command}}}
    )

    data = {"name": call.name, "arguments": call.arguments}
    verdict = blast_radius()({"type": "tool_call", "data": data}, {})

    assert verdict is not None and verdict["result"] == "DENY"


@pytest.mark.asyncio
async def test_operator_passthrough_reaches_spawned_agent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnigent.host.connect import _build_runner_env
    from omnigent.runner.identity import RUNNER_AUTH_SECRET_ENV_VARS
    from omnigent.runtime.harnesses.process_manager import _build_harness_spawn_env

    monkeypatch.setattr("omnigent.onboarding.provider_config.load_config", dict)
    runner_env = _build_runner_env(
        {
            "OMNIGENT_RUNNER_ENV_PASSTHROUGH": ",".join(
                ["XAI_API_KEY", *sorted(RUNNER_AUTH_SECRET_ENV_VARS)]
            ),
            "XAI_API_KEY": "canary-xai",
            "UNRELATED_API_KEY": "canary-unlisted",
            # Windows resolves Path.home() only from USERPROFILE; the spawn path reads state there.
            "USERPROFILE": str(tmp_path),
        },
        server_url="http://server",
        runner_id="runner_test",
        binding_token="canary-binding",
        initial_auth_token="canary-auth",
        workspace=str(tmp_path),
        parent_pid=os.getpid(),
    )
    monkeypatch.setattr("os.environ", runner_env)
    worker_env = _build_harness_spawn_env(None)
    monkeypatch.setattr("os.environ", worker_env)
    captured = tmp_path / "agent-env.json"
    # A script file, not ``-c``: POSIX-style quoting of inline code does not survive
    # the Windows command splitter.
    script = tmp_path / "dump_env.py"
    auth_names = sorted(RUNNER_AUTH_SECRET_ENV_VARS)
    script.write_text(
        "import json, os, pathlib, sys\n"
        "observed = {'XAI_API_KEY': os.environ.get('XAI_API_KEY'),\n"
        "            'unrelated_present': 'UNRELATED_API_KEY' in os.environ,\n"
        f"            'runner_auth_present': any(n in os.environ for n in {auth_names!r})}}\n"
        "pathlib.Path(sys.argv[1]).write_text(json.dumps(observed))\n",
        encoding="utf-8",
    )
    command = shlex.join([sys.executable, str(script), str(captured)])
    executor = AcpExecutor(AcpAgentConfig(command=command))
    try:
        await executor._start_process()
        assert executor._proc is not None
        assert await asyncio.wait_for(executor._proc.wait(), timeout=10) == 0
        observed = json.loads(captured.read_text())
        assert observed["XAI_API_KEY"] == "canary-xai"
        assert not observed["unrelated_present"]
        assert not observed["runner_auth_present"]
    finally:
        await executor.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("initial_status", "final_status", "finishes"),
    [
        (None, None, False),
        ("in_progress", "completed", True),
        ("in_progress", "completed", False),
        ("in_progress", "failed", False),
        ("completed", None, False),
        ("failed", None, False),
        ("in_progress", None, False),
    ],
)
async def test_prompt_idle_timeout_respects_open_tool_calls(
    monkeypatch: pytest.MonkeyPatch,
    initial_status: str | None,
    final_status: str | None,
    finishes: bool,
) -> None:
    idle_timeout = 0.1
    monkeypatch.setattr(acp_executor, "_PROMPT_TIMEOUT_SECONDS", idle_timeout)
    executor = AcpExecutor(AcpAgentConfig(command="agent", omnigent_mcp=False))
    monkeypatch.setattr(executor, "_proc", SimpleNamespace(returncode=None))
    executor._initialized = True
    executor._session_id = "test-session"

    def update(kind: str, tool_status: str) -> None:
        executor._queue.put_nowait(
            {
                "method": "session/update",
                "params": {
                    "update": {"sessionUpdate": kind, "toolCallId": "call", "status": tool_status}
                },
            }
        )

    finish_timer: asyncio.TimerHandle | None = None

    async def send(prompt: dict) -> None:
        nonlocal finish_timer
        if initial_status is not None:
            update("tool_call", initial_status)
        if finishes:

            def finish() -> None:
                update("tool_call_update", "completed")
                executor._pending.pop(prompt["id"]).set_result({"result": {}})

            finish_timer = asyncio.get_running_loop().call_later(idle_timeout * 3, finish)
        elif final_status is not None:
            update("tool_call_update", final_status)

    monkeypatch.setattr(executor, "_send", send)
    try:
        async with asyncio.timeout(3):
            events = [event async for event in executor.run_turn([], [], "")]
    finally:
        if finish_timer is not None:
            finish_timer.cancel()
    if finishes:
        assert isinstance(events[-1], TurnComplete)
    else:
        assert isinstance(events[-1], ExecutorError)
        assert events[-1].message == "Timeout waiting for ACP response"
    assert bool(executor._tool_names) == (initial_status == "in_progress" and final_status is None)


@pytest.mark.asyncio
async def test_a_response_that_arrives_during_the_last_wait_completes_the_turn(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    idle_timeout = 0.1
    monkeypatch.setattr(acp_executor, "_PROMPT_TIMEOUT_SECONDS", idle_timeout)
    executor = AcpExecutor(AcpAgentConfig(command="agent", omnigent_mcp=False))
    monkeypatch.setattr(executor, "_proc", SimpleNamespace(returncode=None))
    executor._initialized = True
    executor._session_id = "test-session"
    timer: asyncio.TimerHandle | None = None

    async def send(prompt: dict) -> None:
        nonlocal timer
        # The response resolves with no notification to wake the queue wait.
        timer = asyncio.get_running_loop().call_later(
            idle_timeout / 2,
            lambda: executor._pending.pop(prompt["id"]).set_result({"result": {}}),
        )

    monkeypatch.setattr(executor, "_send", send)
    try:
        async with asyncio.timeout(3):
            events = [event async for event in executor.run_turn([], [], "")]
    finally:
        if timer is not None:
            timer.cancel()
    assert isinstance(events[-1], TurnComplete)
