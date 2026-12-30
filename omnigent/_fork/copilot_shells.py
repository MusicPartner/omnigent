"""The shell commands that GitHub Copilot leaves running, in each of its forms.

The SDK lists them. The CLI names them only in its recording, by the marks its shell tools put
under a command's output and by its own notes that one has ended.

Only the terminal and the SDK can move a command to the background. ACP has no such request;
there a message during the turn does it.
"""

# ruff: noqa: ARG001

from __future__ import annotations

import functools
import logging
import re
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from omnigent._fork.patches import Patch, register

if TYPE_CHECKING:
    from omnigent._fork.background_commands import Commands

_logger = logging.getLogger(__name__)

_SDK = "omnigent.inner.copilot_executor"
_ACP = "omnigent.inner.acp_executor"
_LOOK_S = 1.0
_REQUEST_S = 10.0
_KEY_WAITS_S = 1.0
_SHELL_TOOLS = re.compile(r"(?:(read|write|stop)_)?(?:powershell|bash)")
# The last mark under a result counts: a command can print text that looks like one.
_MARK = re.compile(
    r"<command started in (?:detached )?background with shellId: (?P<started>[^>\s]+)>"
    r"|shellId: (?P<goes_on>[^\s>]+) (?:is still running (?:in detached background )?after"
    r"|moved to background |is running in the background after)"
    r"|<(?:detached command with )?shellId: (?P<ended>\S+) (?:completed|exited with error"
    r"|was cancelled|failed)"
    r"|<command with id: (?P<gone>\S+) exited with exit code"
)
_END_NOTES = ("shell_completed", "shell_detached_completed")
# With these a process of Copilot begins or ends, and nobody follows the commands of another.
_LAUNCH_EDGES = ("session.start", "session.resume", "session.shutdown")


class RecordedShells:
    """The commands that run on by a recording, which is read on from where it was left."""

    def __init__(self, events_file: Path) -> None:
        self.events_file = events_file
        self._read_to = 0
        # What each open call of a shell tool was given, by call.
        self._calls: dict[str, tuple[str, Mapping[str, Any]]] = {}
        self._running: dict[str, dict[str, Any]] = {}
        # Whether the model gave its last answer, so that only commands keep the turn open.
        self.answered = False
        self._is_last: bool | None = None  # its messages so far ask for no tool

    def read(self) -> Commands:
        """Return the commands that run now, in the order they started."""
        from omnigent._fork.copilot_native_state import _lines

        try:
            if self.events_file.stat().st_size < self._read_to:
                # Copilot took a withdrawn turn out of the file.
                self._read_to = 0
                self._running.clear()
            # Sub-agents start commands too.
            for end, _, record in _lines(self.events_file, self._read_to, sub_agents=True):
                self._read_to = end
                if record is not None and isinstance(record.get("data"), dict):
                    self._follow(str(record.get("type")), record["data"])
                    if not record.get("agentId"):
                        self._follow_answer(str(record.get("type")), record["data"])
        except FileNotFoundError:
            pass  # it comes with the first message
        return list(self._running.values())

    def _follow(self, kind: str, data: dict[str, Any]) -> None:
        call_id = str(data.get("toolCallId"))
        if kind in _LAUNCH_EDGES:
            self._running.clear()
            self._calls.clear()
        elif kind == "tool.execution_start":
            tool, given = str(data.get("toolName")), data.get("arguments")
            if _SHELL_TOOLS.fullmatch(tool):
                self._calls[call_id] = (tool, given if isinstance(given, dict) else {})
        elif kind == "tool.execution_complete" and call_id in self._calls:
            result = data.get("result")
            text = result.get("content") if isinstance(result, dict) else None
            self._end_call(*self._calls.pop(call_id), str(text), data.get("success") is True)
        elif kind == "system.notification":
            note = data.get("kind")
            if isinstance(note, dict) and note.get("type") in _END_NOTES:
                self._running.pop(str(note.get("shellId")), None)

    def _follow_answer(self, kind: str, data: dict[str, Any]) -> None:
        if kind in (*_LAUNCH_EDGES, "user.message", "assistant.turn_start"):
            self.answered, self._is_last = False, None
        elif kind == "assistant.message":
            self._is_last = self._is_last is not False and not data.get("toolRequests")
        elif kind == "assistant.turn_end":
            # A turn that was stopped or failed ends without a message.
            self.answered = self._is_last is True

    def _end_call(self, tool: str, given: Mapping[str, Any], text: str, worked: bool) -> None:
        if tool.startswith("stop_") and worked:
            self._running.pop(str(given.get("shellId")), None)
        marks = list(_MARK.finditer(text))
        if not marks:
            return
        mark = marks[-1]
        if ended := mark["ended"] or mark["gone"]:
            self._running.pop(ended, None)
        # Only the tool that starts a command is given it; the others read or feed one.
        elif not tool.startswith(("read_", "write_", "stop_")):
            shell_id = mark["started"] or mark["goes_on"]
            self._running[shell_id] = _shown(
                shell_id, given.get("command"), given.get("description")
            )


def _shown(shell_id: str, command: object, description: object) -> dict[str, Any]:
    """One command as the server takes it for the page."""
    named = {"command": command, "description": description}
    texts = {key: value for key, value in named.items() if isinstance(value, str) and value}
    return {"id": shell_id, "type": "shell", "status": "running", **texts}


async def report_terminal_shells(connection: Mapping[str, Any], events_file: Path) -> None:
    """Show the commands that the terminal of *connection*'s session leaves running."""
    import asyncio

    from omnigent._fork.background_commands import runner_commands

    runner = runner_commands()
    if runner is None:
        return  # started without a runner, by the command line
    session_id = connection["session_id"]
    shells = RecordedShells(events_file)
    try:
        while True:
            try:
                await runner.show(session_id, await asyncio.to_thread(shells.read))
            except OSError:
                _logger.warning("copilot-native: could not read the commands", exc_info=True)
            await asyncio.sleep(_LOOK_S)
    finally:
        # The terminal is gone, or the chat went on in another session.
        runner.clear(session_id)


def move_in_terminal(session_id: str) -> None:
    """Press Copilot's own keys for it, if its terminal waits for a command."""
    from omnigent._fork import copilot_native_pane as pane_of
    from omnigent._fork.copilot_native_open_calls import _COMMAND_TOOLS, _open_calls
    from omnigent.harnesses.copilot_native import bridge

    bridge_dir = bridge.bridge_dir_for_session_id(session_id)
    info = bridge._wait_for_tmux_info(bridge_dir, timeout_s=_KEY_WAITS_S)
    terminal = (info["socket_path"], info["tmux_target"])
    # A message that is being typed would get the keys in between.
    typing = pane_of._typing[bridge_dir]
    if not typing.acquire(timeout=_KEY_WAITS_S):
        raise RuntimeError("a message is being typed into the terminal")
    try:
        composer = pane_of._composer(bridge._capture_pane(*terminal))
        runs = any(
            call.tool in _COMMAND_TOOLS for call in (_open_calls(bridge_dir) or {}).values()
        )
        # A question would take the letter as an answer, and an empty turn as text.
        if runs and composer is not None and composer.has_the_keys:
            bridge._run_tmux(terminal[0], "send-keys", "-t", terminal[1], "C-x", "b")
    finally:
        typing.release()


def _sdk_commands(_original: None, _module: Any) -> Callable[..., Any]:
    async def background_commands(self: Any, session_key: str) -> Commands:
        from omnigent._fork.copilot_live_mcp import _session

        session = _session(self, session_key)
        if session is None:
            return []
        listed = (await session.rpc.tasks.list(timeout=_REQUEST_S)).tasks
        return [
            _shown(task.id, task.command, task.description)
            for task in listed
            if task.type == "shell"
            and task.status.value == "running"
            and task.execution_mode is not None
            and task.execution_mode.value == "background"
        ]

    return background_commands


def _sdk_move(_original: None, _module: Any) -> Callable[..., Any]:
    async def run_in_background(self: Any, session_key: str) -> None:
        from omnigent._fork.copilot_live_mcp import _session

        if (session := _session(self, session_key)) is not None:
            await session.rpc.tasks.promote_current_to_background(timeout=_REQUEST_S)

    return run_in_background


def _acp_commands(_original: None, _module: Any) -> Callable[..., Any]:
    async def background_commands(self: Any, session_key: str) -> Commands:
        import asyncio

        from omnigent._fork.copilot_cli import _recording_folder
        from omnigent.inner.copilot_cli_agent import drives_copilot_cli

        if self._session_id is None or not drives_copilot_cli(self):
            return []
        events_file = _recording_folder(self, self._session_id) / "events.jsonl"
        shells = self.__dict__.get("_omnigent_shells")
        if shells is None or shells.events_file != events_file:
            shells = self.__dict__["_omnigent_shells"] = RecordedShells(events_file)
        commands: Commands = await asyncio.to_thread(shells.read)
        if commands and shells.answered and self._queue.empty():
            # Copilot ends an answered turn only after its commands. A quiet one, like a server,
            # is no stalled agent, which the executor would give up; any message shows it is not.
            # Before the answer the silence counts as ever.
            self._queue.put_nowait({})
        return commands

    return background_commands


def _with_commands_route(original: Callable[..., Any], module: Any) -> Callable[..., Any]:
    """Let the runner ask a harness process, whose executor may have either method."""

    @functools.wraps(original)
    def build_router(self: Any) -> Any:
        router = original(self)

        async def answer(request: Any) -> Any:
            if denied := self._check_auth(request):
                return denied
            self._check_conversation_id(request, request.path_params["conversation_id"])
            # Before the first turn there is no executor, and nothing runs.
            executor = getattr(self, "_executor", None)
            if request.method == "GET":
                read = getattr(executor, "background_commands", None)
                commands = await read(self._session_key) if read else []
                return module.JSONResponse({"commands": commands})
            move = getattr(executor, "run_in_background", None)
            if move is None:
                return module.Response(status_code=204)
            await move(self._session_key)
            return module.Response(status_code=200)

        router.add_route(
            "/sessions/{conversation_id}/background-commands", answer, methods=["GET", "POST"]
        )
        return router

    return build_router


register(
    Patch(
        "omnigent.runtime.harnesses._scaffold",
        "HarnessApp._build_v1_router",
        _with_commands_route,
        "21ab20331f75e72e",
        "the runner asks a harness for the commands it left running, and moves one there",
    )
)
for _module, _attr, _factory, _reason in (
    (_SDK, "CopilotExecutor.background_commands", _sdk_commands, "the SDK lists them"),
    (_SDK, "CopilotExecutor.run_in_background", _sdk_move, "the SDK moves one"),
    (_ACP, "AcpExecutor.background_commands", _acp_commands, "the CLI's recording names them"),
):
    register(Patch(_module, _attr, _factory, None, _reason, create=True))
