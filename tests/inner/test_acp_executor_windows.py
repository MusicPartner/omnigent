"""Fork-owned tests for acp_executor, kept out of the upstream test file.

A Windows host names a shell call through ``omnigent.inner.windows_tool_dialect``.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import shlex
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from omnigent.inner import acp_executor
from omnigent.inner.acp_executor import AcpAgentConfig, AcpExecutor
from omnigent.inner.datamodel import OSEnvSpec
from omnigent.inner.executor import ExecutorConfig, ExecutorError, TurnComplete
from omnigent.inner.sandbox import HarnessSandboxValidationError
from omnigent.inner.tool_event_wrappers import permission_event
from omnigent.runtime.tool_events import PolicyToolCall, tool_event_port
from tests.inner.test_acp_executor import _CWD_POLICY_CASES, _model_option, _models_result


def _policy_call(executor: AcpExecutor, params: dict[str, object]) -> PolicyToolCall:
    """The permission request as policies and the approval card see it."""
    event = permission_event(executor, params)
    assert event is not None
    return tool_event_port(executor).policy_call(event)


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
    ("path", "expected"),
    [
        (r"src\a.py", "src/a.py"),
        (r"{cwd}\src\a.py", "src/a.py"),
        ("{cwd}/src/a.py", "src/a.py"),
        (r"{cwd}\..\a.py", r"{parent}\a.py"),
        (r"\\host\share\a.py", r"\\host\share\a.py"),
        ("Q:/other/a.py", r"Q:\other\a.py"),
    ],
)
@pytest.mark.skipif(sys.platform != "win32", reason="drive letters and backslash separators")
def test_edit_targets_are_relative_to_the_workspace_on_windows(
    tmp_path: Path, path: str, expected: str
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    ex = AcpExecutor(AcpAgentConfig(command="x"), cwd=str(workspace))
    names = {"cwd": str(workspace), "parent": str(tmp_path)}

    raw_input = {"path": path.format(**names)}
    call = _policy_call(ex, {"toolCall": {"kind": "edit", "rawInput": raw_input}})

    assert (call.name, call.arguments["paths"]) == ("sys_os_edit", [expected.format(**names)])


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


@pytest.mark.asyncio
async def test_model_override_skipped_when_agent_has_no_model_option() -> None:
    """
    An agent advertising options but no ``model`` one is left alone.

    **What breaks if this fails**: every turn sends a doomed request to agents
    that simply don't support switching (goose, kilocode, …).
    """
    ex = AcpExecutor(AcpAgentConfig(command="x", model="some-model"))
    ex._handle_session_update(
        {"sessionUpdate": "config_option_update", "configOptions": [{"id": "mode"}]}
    )
    ex._rpc = AsyncMock()  # type: ignore[assignment]
    await ex._apply_model_override("s1", None)
    ex._rpc.assert_not_awaited()
    assert ex._model_switch_supported is False


@pytest.mark.asyncio
async def test_model_override_rejection_latches_off_and_does_not_raise() -> None:
    """
    A rejected optional default is logged and not retried, never fatal.

    **What breaks if this fails**: an agent that doesn't implement
    ``session/set_config_option`` fails the whole turn instead of answering on
    the model it already has.
    """
    ex = AcpExecutor(AcpAgentConfig(command="x", model="m2"))
    ex._handle_session_update(_model_option("m1"))
    ex._rpc = AsyncMock(return_value={"error": {"code": -32601, "message": "unsupported"}})  # type: ignore[assignment]

    await ex._apply_model_override("s1", None)
    assert ex._model_switch_supported is False
    assert ex._active_model == "m1"  # unchanged

    # Latched off: another default-only turn must not retry.
    ex._rpc.reset_mock()
    await ex._apply_model_override("s1", None)
    ex._rpc.assert_not_awaited()


@pytest.mark.asyncio
async def test_model_override_trusts_echoed_value_over_request() -> None:
    """
    When an optional default switch echoes a different ``currentValue``, record
    the echo instead of the request.

    An agent may normalize the id or silently keep its current model while still
    returning success. ``currentValue`` is the only trustworthy record, so
    ``_active_model`` must reflect it. Because the request was not actually
    reached, the next turn must be free to retry it.

    **What breaks if this fails**: ``_active_model`` reflects a model the agent
    never switched to, so a later ``/model`` for the requested id is wrongly
    skipped as already-active.
    """
    ex = AcpExecutor(AcpAgentConfig(command="x", model="gemini-3-1-pro-low"))
    ex._handle_session_update(_model_option("swe-1-7-medium"))

    async def fake_rpc(method, params, timeout=30.0):
        # Agent accepts the call but reports a different (normalized) id.
        return {"result": {"configOptions": [{"id": "model", "currentValue": "gemini-3-1-pro"}]}}

    ex._rpc = fake_rpc  # type: ignore[assignment]
    await ex._apply_model_override("s1", None)

    # Echo wins over the request.
    assert ex._active_model == "gemini-3-1-pro"
    # The requested id was not reached, so a later turn still attempts it.
    calls: list[str] = []

    async def tracking_rpc(method, params, timeout=30.0):
        calls.append(params["value"])
        return {"result": {"configOptions": [{"id": "model", "currentValue": params["value"]}]}}

    ex._rpc = tracking_rpc  # type: ignore[assignment]
    await ex._apply_model_override("s1", "gemini-3-1-pro-low")
    assert calls == ["gemini-3-1-pro-low"]


@pytest.mark.asyncio
async def test_set_model_default_rejection_does_not_block_explicit_pick() -> None:
    """
    A rejected catalog default does not fail the turn or block explicit picks.

    **What breaks if this fails**: an agent that cannot switch models loses the
    turn entirely instead of answering on the model it already has.
    """
    ex = AcpExecutor(AcpAgentConfig(command="x", model="bogus/model"))
    ex._note_session_models(_models_result("vendor/default", "vendor/default"))
    calls: list[str] = []

    async def failing_rpc(method, params, timeout=30.0):
        calls.append(method)
        return {"error": {"message": "unknown model"}} if len(calls) == 1 else {"result": {}}

    ex._rpc = failing_rpc  # type: ignore[assignment]
    await ex._apply_model_override("s1", None)

    assert ex._model_switch_supported is False
    assert ex._active_model == "vendor/default"

    # Later default-only turns do not retry, but an explicit pick still can.
    await ex._apply_model_override("s1", None)
    assert calls == ["session/set_model"]
    await ex._apply_model_override("s1", "another/model")
    assert calls == ["session/set_model", "session/set_model"]
    assert ex._active_model == "another/model"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("selection", "failure"),
    [
        (selection, failure)
        for selection in ("curated", "uncurated")
        for failure in ("rpc-error", "no-option", "different-echo", "timeout")
    ]
    + [("catalog", "rpc-error")],
)
async def test_explicit_model_failure_stops_before_prompt_and_remains_retryable(
    selection: str,
    failure: str,
) -> None:
    """An unsuccessful explicit pick must never send the turn on the previous model."""
    available = ("model-a", "model-b") if selection == "curated" else ()
    ex = AcpExecutor(AcpAgentConfig(command="x", available_models=available, omnigent_mcp=False))
    ex._proc = type("P", (), {"returncode": None})()  # type: ignore[assignment]
    ex._reader_task = Mock(spec=asyncio.Task)
    ex._reader_task.done.return_value = False
    ex._initialized = True
    ex._session_id = "s1"
    ex._handle_session_update(_model_option("model-a"))
    if selection == "catalog":
        ex._note_session_models(_models_result("model-a", "model-a", "model-b"))
    if failure == "no-option":
        ex._config_option_ids = {"mode"}
        ex._model_config_option_id = None
    ex._send = AsyncMock()  # type: ignore[method-assign]
    response = (
        {"result": {"configOptions": [{"id": "model", "currentValue": "model-a"}]}}
        if failure == "different-echo"
        else {"error": {"message": "model unavailable"}}
    )
    ex._rpc = AsyncMock(  # type: ignore[assignment]
        return_value=response,
        side_effect=TimeoutError("switch timed out") if failure == "timeout" else None,
    )

    async def collect_events():
        return [
            event
            async for event in ex.run_turn(
                [{"role": "user", "content": "hello"}], [], "", ExecutorConfig(model="model-b")
            )
        ]

    events = await asyncio.wait_for(collect_events(), timeout=1.0)
    assert len(events) == 1
    error = events[0]
    assert isinstance(error, ExecutorError)
    assert "ACP model selection failed" in error.message
    assert error.retryable and error.preserve_session
    ex._send.assert_not_awaited()
    assert ex._session_id == "s1"
    assert ex._model_switch_supported
    assert ex._active_model == (None if failure == "timeout" else "model-a")
    if failure == "no-option":
        ex._rpc.assert_not_awaited()

    ex._handle_session_update(_model_option("model-a"))
    ex._rpc = AsyncMock(
        return_value={
            "result": {
                "configOptions": [  # type: ignore[assignment]
                    {"id": "model", "currentValue": "model-b"},
                ]
            }
        }
    )
    await ex._apply_model_override("s1", "model-b")
    ex._rpc.assert_awaited_once()
    assert ex._active_model == "model-b"


@pytest.mark.asyncio
@pytest.mark.parametrize(("os_env", "sandbox_requested"), _CWD_POLICY_CASES)
async def test_start_process_guard_raises_clear_error_on_deleted_cwd(
    tmp_path: Path, os_env: OSEnvSpec | None, sandbox_requested: bool
) -> None:
    """Unconfined sessions retain ordinary workspace errors."""
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    ex = AcpExecutor(AcpAgentConfig(command="agent --acp"), cwd=str(workspace), os_env=os_env)
    assert ex._cwd == str(workspace)

    # Simulate the workspace being deleted after the executor was constructed.
    workspace.rmdir()

    events = []
    try:
        with (
            pytest.raises(HarnessSandboxValidationError)
            if sandbox_requested
            else contextlib.nullcontext()
        ) as failure:
            async for ev in ex.run_turn([{"role": "user", "content": "hi"}], [], ""):
                events.append(ev)
    finally:
        await ex.close()

    error_events = [e for e in events if isinstance(e, ExecutorError)]
    if failure is not None:
        assert type(failure.value.__cause__) is RuntimeError
        assert not error_events
        assert str(workspace) not in failure.value.client_message
        assert failure.value.client_message == (
            "The working directory is unavailable. Choose an existing workspace and retry."
        )
        msg = str(failure.value.__cause__)
    else:
        assert error_events, f"expected ExecutorError, got: {[type(e).__name__ for e in events]}"
        msg = error_events[0].message
    assert "working directory" in msg, f"expected 'working directory' in: {msg!r}"
    assert repr(str(workspace)) in msg, f"expected path in: {msg!r}"
