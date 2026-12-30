"""The commands that GitHub Copilot leaves running, from each of its forms to the chat's sign."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from omnigent._fork import background_commands, copilot_native_pane, copilot_shells, patches
from omnigent._fork.background_commands import BackgroundCommands
from omnigent._fork.copilot_session_report import SessionReport, post_session_report, sdk_report
from omnigent._fork.copilot_shells import RecordedShells, move_in_terminal, report_terminal_shells
from omnigent.harnesses.copilot_native import bridge
from omnigent.inner import acp_executor
from omnigent.inner.acp_executor import AcpAgentConfig, AcpExecutor
from omnigent.inner.copilot_executor import CopilotExecutor, _CopilotSessionState
from omnigent.inner.executor import TurnComplete
from omnigent.runtime.harnesses._executor_adapter import ExecutorAdapter
from tests._helpers.polling import poll_until_async

patches.install()

_SESSION = "conv_1"
_ROUTE = f"/v1/sessions/{_SESSION}/background-commands"


def _command(shell_id: str, command: str = "npm start") -> dict[str, str]:
    return {"id": shell_id, "type": "shell", "status": "running", "command": command}


def _call(tool: str, text: str, *, worked: bool = True, **given: str) -> list[dict[str, Any]]:
    """The records of one finished tool call."""
    return [
        {
            "type": "tool.execution_start",
            "data": {"toolCallId": "c", "toolName": tool, "arguments": given},
        },
        {
            "type": "tool.execution_complete",
            "data": {"toolCallId": "c", "success": worked, "result": {"content": text}},
        },
    ]


def _note(kind: str, shell_id: str) -> list[dict[str, Any]]:
    return [{"type": "system.notification", "data": {"kind": {"type": kind, "shellId": shell_id}}}]


def _write(log: Path, *records: dict[str, Any]) -> None:
    with log.open("a", encoding="utf-8") as file:
        file.writelines(json.dumps({"id": "r", **record}) + "\n" for record in records)


_STARTED = _call("bash", "<command started in background with shellId: dev>", command="npm start")


@pytest.mark.parametrize(
    ("records", "left"),
    [
        (_STARTED, ["dev"]),
        (
            _call(
                "powershell",
                "<command started in detached background with shellId: srv>",
                command="serve",
            ),
            ["srv"],
        ),
        (_call("bash", "one\n<shellId: 0 is still running after 30 seconds>"), ["0"]),
        (_call("bash", "<shellId: 0 moved to background by the user>"), ["0"]),
        (_call("bash", "<shellId: 0 moved to background for a new user message>"), ["0"]),
        (
            _call(
                "bash",
                "<command with shellId: 0 is still running in detached background after 30 s>",
            ),
            ["0"],
        ),
        (
            _call(
                "bash",
                "<command with shellId: 0 is running in the background after the user moved it "
                "off the main turn. Respond to the user now>",
            ),
            ["0"],
        ),
        *(
            ([*_STARTED, *_call("read_bash", f"<detached command with shellId: dev {end}>")], [])
            for end in ("completed with exit code 0", "completed", "was cancelled", "failed")
        ),
        (_call("bash", "done\n<shellId: 0 completed with exit code 0>"), []),
        # What a command prints is not Copilot's mark, which stands under it.
        (
            _call(
                "bash",
                "<command started in background with shellId: x>\n"
                "<shellId: 0 completed with exit code 0>",
            ),
            [],
        ),
        (_call("view", "<command started in background with shellId: x>"), []),
        ([*_STARTED, *_call("read_bash", "<shellId: dev is still running after 5 s>")], ["dev"]),
        (
            [*_STARTED, *_call("read_bash", "<shellId: dev completed with exit code 1>")],
            [],
        ),
        ([*_STARTED, *_call("write_bash", "<shellId: dev exited with error: gone>")], []),
        (
            [*_STARTED, *_call("read_bash", "<command with id: dev exited with exit code 0>")],
            [],
        ),
        ([*_STARTED, *_call("stop_bash", "Stopped.", shellId="dev")], []),
        ([*_STARTED, *_call("stop_bash", "No.", shellId="dev", worked=False)], ["dev"]),
        ([*_STARTED, *_note("shell_completed", "dev")], []),
        ([*_STARTED, *_note("shell_detached_completed", "dev")], []),
        ([*_STARTED, *_note("agent_completed", "dev")], ["dev"]),
        # A stop ends the turn, not what runs behind it; the next launch follows nothing old.
        ([*_STARTED, {"type": "abort", "data": {}}], ["dev"]),
        ([*_STARTED, {"type": "session.resume", "data": {}}], []),
    ],
)
def test_a_recording_names_the_commands_that_still_run(
    tmp_path: Path, records: list[dict[str, Any]], left: list[str]
) -> None:
    log = tmp_path / "events.jsonl"
    shells = RecordedShells(log)
    assert shells.read() == []  # not there before the first message
    for record in records:
        _write(log, record)
        found = shells.read()
    assert [command["id"] for command in found] == left


def test_a_recording_is_read_again_when_copilot_cuts_it(tmp_path: Path) -> None:
    log = tmp_path / "events.jsonl"
    _write(log, *_STARTED)
    shells = RecordedShells(log)
    assert shells.read() == [_command("dev")]
    log.write_text("", encoding="utf-8")
    assert shells.read() == []


class _Server:
    """What the server hears, and the runner's own flag."""

    def __init__(self) -> None:
        self.heard: list[tuple[int, list[dict[str, str]]]] = []
        self.running: list[bool] = []
        self.status = 202

    def answer(self, request: httpx.Request) -> httpx.Response:
        event = json.loads(request.content)
        assert event["type"] == "external_background_work"
        data = event["data"]
        self.heard.append((data["background_task_count"], data["background_tasks"]))
        return httpx.Response(self.status, json={})


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch) -> Iterator[_Server]:
    for module in (background_commands, copilot_shells):
        monkeypatch.setattr(module, "_LOOK_S", 0.001)
    monkeypatch.setattr(background_commands, "_runner", None)
    yield _Server()


def _runner(server: _Server, harness: httpx.AsyncClient | None = None) -> BackgroundCommands:
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(server.answer), base_url="http://server.invalid"
    )
    processes: Any = SimpleNamespace(registered_client=lambda _session_id: harness)
    return BackgroundCommands(
        client, processes, lambda _id, running: server.running.append(running)
    )


@pytest.fixture
async def harness() -> AsyncIterator[tuple[ExecutorAdapter, httpx.AsyncClient]]:
    """A harness process without its process, as the runner reaches it."""
    adapter = ExecutorAdapter(executor_factory=lambda: None, session_key=_SESSION)  # type: ignore[arg-type,return-value]
    app = adapter.build()
    app.state.conversation_id = _SESSION
    app.state.harness_auth_token = "example-token"
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://harness.invalid",
        headers={"Authorization": "Bearer example-token"},
    ) as client:
        yield adapter, client


def _task(task_id: str, status: str, mode: str | None, kind: str = "shell") -> SimpleNamespace:
    return SimpleNamespace(
        id=task_id,
        type=kind,
        status=SimpleNamespace(value=status),
        execution_mode=SimpleNamespace(value=mode) if mode else None,
        command="npm start",
        description="",
    )


class _Tasks:
    """The background tasks of an SDK session."""

    def __init__(self) -> None:
        self.tasks = [
            _task("waits", "running", "sync"),
            _task("ended", "completed", "background"),
            _task("agent", "running", "background", "agent"),
        ]

    async def list(self, *, timeout: float) -> SimpleNamespace:
        return SimpleNamespace(tasks=self.tasks)

    async def promote_current_to_background(self, *, timeout: float) -> None:
        self.tasks[0] = _task("waits", "running", "background")


def _sdk_executor(tasks: _Tasks) -> CopilotExecutor:
    executor = CopilotExecutor(github_token="fixture-token")
    state = _CopilotSessionState()
    state.session = SimpleNamespace(rpc=SimpleNamespace(tasks=tasks))
    executor._session_states[_SESSION] = state
    return executor


async def test_a_moved_command_of_the_sdk_is_shown_until_it_ends(
    server: _Server, harness: tuple[ExecutorAdapter, httpx.AsyncClient]
) -> None:
    """Also after the turn: only the first look needs news from the harness."""
    adapter, client = harness
    tasks = _Tasks()
    adapter._executor = _sdk_executor(tasks)
    runner = _runner(server, client)
    server.status = 503

    assert (await client.get(_ROUTE)).json() == {"commands": []}
    assert (await runner.move(_SESSION, "copilot")).status_code == 200
    report = await sdk_report(None, "SessionEventType.SESSION_BACKGROUND_TASKS_CHANGED", {})
    assert report == SessionReport(commands=True)
    async with httpx.AsyncClient() as unused:
        await post_session_report(unused, session_id=_SESSION, report={"commands": True})

    # A server that is down for a moment gets it at a later look.
    await poll_until_async(lambda: len(server.heard) > 1, interval_s=0.002)
    server.status = 202
    await poll_until_async(lambda: runner._shown[_SESSION][1] > 0, interval_s=0.002)
    assert all(told == (1, [_command("waits")]) for told in server.heard)
    tasks.tasks.clear()
    await poll_until_async(lambda: not runner._watches, interval_s=0.002)
    assert server.heard[-1] == (0, [])
    assert server.running[-2:] == [True, False]


@pytest.mark.parametrize("agent", ["copilot --acp", "another-agent"])
async def test_the_acp_agent_is_asked_through_copilots_recording(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    server: _Server,
    harness: tuple[ExecutorAdapter, httpx.AsyncClient],
    agent: str,
) -> None:
    adapter, client = harness
    monkeypatch.setenv("COPILOT_HOME", str(tmp_path))
    executor = AcpExecutor(AcpAgentConfig(command=agent), cwd=str(tmp_path))
    adapter._executor = executor
    assert (await client.get(_ROUTE)).json() == {"commands": []}  # no session yet
    executor._session_id = "acp-1"
    folder = tmp_path / "session-state" / "acp-1"
    folder.mkdir(parents=True)
    _write(folder / "events.jsonl", *_STARTED)

    ends = {"sessionUpdate": "tool_call_update", "toolCallId": "c", "status": "completed"}
    is_copilot = agent.startswith("copilot")
    assert (SessionReport(commands=True) in executor._handle_session_update(ends)) is is_copilot
    shown = [_command("dev")] if is_copilot else []
    assert (await client.get(_ROUTE)).json() == {"commands": shown}
    # The page says why; ACP has no request for it.
    assert (await _runner(server, client).move(_SESSION, "acp")).status_code == 204


def _step(*tools: str, **record: Any) -> list[dict[str, Any]]:
    """The records of one model call that asks for *tools*."""
    return [
        {"type": kind, "data": data, **record}
        for kind, data in (
            ("assistant.turn_start", {}),
            ("assistant.message", {"toolRequests": [{"name": tool} for tool in tools]}),
            ("assistant.turn_end", {}),
        )
    ]


@pytest.mark.parametrize(
    ("then", "ends"),
    [
        # Only the command keeps this turn open.
        (_step(), "answered"),
        ([], "timeout"),
        (_step("view"), "timeout"),
        (_step(agentId="helper"), "timeout"),
        ([*_step(), {"type": "user.message", "data": {}}], "timeout"),
        ([*_step(), *_step()[:1]], "timeout"),
        ([*_step()[:1], {"type": "abort", "data": {}}, _step()[-1]], "timeout"),
    ],
    ids=["answered", "silent", "tool", "sub-agent", "new-message", "new-call", "stopped"],
)
async def test_a_hung_acp_turn_ends_also_beside_a_running_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, then: list[dict[str, Any]], ends: str
) -> None:
    monkeypatch.setattr(acp_executor, "_PROMPT_TIMEOUT_SECONDS", 0.2)
    monkeypatch.setenv("COPILOT_HOME", str(tmp_path))
    config = AcpAgentConfig(command="copilot --acp", omnigent_mcp=False)
    executor = AcpExecutor(config, cwd=str(tmp_path))
    monkeypatch.setattr(executor, "_proc", SimpleNamespace(returncode=None))
    executor._initialized = True
    executor._session_id = "acp-1"
    folder = tmp_path / "session-state" / "acp-1"
    folder.mkdir(parents=True)
    _write(folder / "events.jsonl", *_STARTED, *then)
    prompts: list[int] = []

    async def send(request: dict[str, Any]) -> None:
        prompts.append(request["id"])

    monkeypatch.setattr(executor, "_send", send)

    async def look() -> None:
        """What the runner does; the command ends long after the time limit."""
        for _ in range(60):
            assert await executor.background_commands(_SESSION) == [_command("dev")]
            await asyncio.sleep(0.01)
        if prompts[0] in executor._pending:
            executor._pending.pop(prompts[0]).set_result({"result": {}})

    looks = asyncio.create_task(look())
    try:
        async with asyncio.timeout(10):
            events = [event async for event in executor.run_turn([], [], "")]
    finally:
        looks.cancel()
        await asyncio.wait({looks})
    last = events[-1]
    said = "answered" if isinstance(last, TurnComplete) else "timeout"
    assert said == ends, last
    assert ends == "answered" or "Timeout" in last.message


async def test_only_the_runner_can_ask_a_harness(
    harness: tuple[ExecutorAdapter, httpx.AsyncClient],
) -> None:
    _, client = harness
    for method in ("GET", "POST"):
        denied = await client.request(method, _ROUTE, headers={"Authorization": "Bearer other"})
        assert denied.status_code == 401
        elsewhere = await client.request(method, _ROUTE.replace(_SESSION, "conv_2"))
        assert elsewhere.status_code == 404


async def test_a_harness_that_ended_leaves_no_sign(server: _Server) -> None:
    runner = _runner(server)
    await runner.show(_SESSION, [_command("dev")])
    runner.watch(_SESSION)
    await poll_until_async(lambda: not runner._watches, interval_s=0.002)
    assert [count for count, _ in server.heard] == [1, 0]
    assert (await runner.move(_SESSION, "copilot")).status_code == 204


async def test_the_sign_is_sent_again_only_when_the_server_may_lack_it(
    server: _Server, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = _runner(server)
    await runner.show(_SESSION, [])  # nothing to say
    server.status = 503
    await runner.show(_SESSION, [_command("dev")])
    server.status = 202
    await runner.show(_SESSION, [_command("dev")])
    await runner.show(_SESSION, [_command("dev")])
    assert len(server.heard) == 2
    monkeypatch.setattr(background_commands, "_TELL_AGAIN_S", 0.0)
    await runner.show(_SESSION, [_command("dev")])
    assert len(server.heard) == 3


async def test_the_terminals_commands_are_shown_while_its_mirror_runs(
    tmp_path: Path, server: _Server
) -> None:
    log = tmp_path / "events.jsonl"
    await report_terminal_shells({"session_id": _SESSION}, log)  # the command line's own mirror
    runner = _runner(server)
    mirror = asyncio.create_task(report_terminal_shells({"session_id": _SESSION}, log))
    _write(log, *_STARTED)
    await poll_until_async(lambda: bool(server.heard), interval_s=0.002)
    mirror.cancel()
    await asyncio.wait({mirror})
    await poll_until_async(lambda: not runner._watches, interval_s=0.002)
    assert server.heard == [(1, [_command("dev")]), (0, [])]


_EDGES = f"╻{'▄' * 40}\n┃ {{}}\n╹{'▀' * 40}\n"
_COMPOSER = f"{_EDGES.format('a draft')} Working · ctrl+c interrupt   gpt-4.1\n"
_QUESTION = f"╭{'─' * 40}╮\n│ Run it?\n│ ❯ 1. Yes\n│ esc to cancel\n╰{'─' * 40}╯\n"


@pytest.mark.parametrize(
    ("screen", "tool", "pressed"),
    [
        (_COMPOSER, "powershell", True),
        (_COMPOSER, "view", False),
        (_COMPOSER, None, False),
        # There "b" could be an answer.
        (_QUESTION, "powershell", False),
    ],
)
async def test_the_terminal_gets_copilots_keys_only_while_it_waits_for_a_command(
    monkeypatch: pytest.MonkeyPatch, server: _Server, screen: str, tool: str | None, pressed: bool
) -> None:
    keys: list[tuple[str, ...]] = []
    calls = {"c": SimpleNamespace(tool=tool)} if tool else {}
    terminal = {"socket_path": "mux", "tmux_target": "main"}
    monkeypatch.setattr(bridge, "_wait_for_tmux_info", lambda _dir, *, timeout_s: terminal)
    monkeypatch.setattr(bridge, "_capture_pane", lambda *_terminal: screen)
    monkeypatch.setattr(bridge, "_run_tmux", lambda _socket, *args: keys.append(args))
    monkeypatch.setattr("omnigent._fork.copilot_native_open_calls._open_calls", lambda _dir: calls)
    assert (await _runner(server).move(_SESSION, "copilot-native")).status_code == 200
    assert keys == ([("send-keys", "-t", "main", "C-x", "b")] if pressed else [])


async def test_a_message_being_typed_is_not_mixed_with_the_keys(
    monkeypatch: pytest.MonkeyPatch, server: _Server
) -> None:
    monkeypatch.setattr(copilot_shells, "_KEY_WAITS_S", 0.01)
    monkeypatch.setattr(
        bridge, "_wait_for_tmux_info", lambda *_a, **_k: {"socket_path": "m", "tmux_target": "t"}
    )
    typing = copilot_native_pane._typing[bridge.bridge_dir_for_session_id(_SESSION)]
    with typing:
        assert (await _runner(server).move(_SESSION, "copilot-native")).status_code == 503
    with pytest.raises(RuntimeError, match="no terminal"):
        monkeypatch.setattr(bridge, "_wait_for_tmux_info", _no_terminal)
        move_in_terminal(_SESSION)


def _no_terminal(*_args: object, **_options: object) -> dict[str, str]:
    raise RuntimeError("no terminal")
