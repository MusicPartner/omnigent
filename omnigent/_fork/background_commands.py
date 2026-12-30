"""Commands of a session that go on running: the chat's sign for them, and "Run in background".

The harness process knows the commands, and only the runner reaches the server. So the harness
says that something changed, and the runner then asks it for the list until none is left, which
can be long after the turn. A native terminal has no such process: whoever reads its recording
shows the list itself.
"""

from __future__ import annotations

import asyncio
import logging
import math
import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

import httpx
from fastapi.responses import Response

from omnigent.util.http_retry import wait_out_rate_limits

if TYPE_CHECKING:
    from omnigent.runtime.harnesses.process_manager import HarnessProcessManager

_logger = logging.getLogger(__name__)

Commands = list[dict[str, Any]]

_LOOK_S = 2.0
_REQUEST_TIMEOUT_S = 15.0
# A server that was restarted has lost the list.
_TELL_AGAIN_S = 60.0


class BackgroundCommands:
    """The runner's side: asks the harnesses, and tells the server."""

    def __init__(
        self,
        server_client: httpx.AsyncClient,
        process_manager: HarnessProcessManager | None,
        publish_running: Callable[[str, bool], None],
    ) -> None:
        """
        :param publish_running: The runner's own flag for a session whose command outlives its
            turn: it marks the session in the list and keeps a native terminal open.
        """
        global _runner
        self._server = server_client
        self._processes = process_manager
        self._publish_running = publish_running
        # By session, what the server was told and when.
        self._shown: dict[str, tuple[Commands, float]] = {}
        self._watches: dict[str, asyncio.Task[None]] = {}
        self._changed: set[str] = set()
        _runner = self

    async def show(self, session_id: str, commands: Commands) -> None:
        """Show *commands* as the ones of *session_id* that still run."""
        shown, since = self._shown.get(session_id, ([], 0.0))
        now = time.monotonic()
        if commands == shown and (not commands or now - since < _TELL_AGAIN_S):
            return
        self._publish_running(session_id, bool(commands))
        if commands:
            # Until the server has it, this is due again at the next look.
            self._shown[session_id] = (commands, -math.inf)
        data = {"background_task_count": len(commands), "background_tasks": commands}
        try:
            answer = await wait_out_rate_limits(
                lambda: self._server.post(
                    f"/v1/sessions/{session_id}/events",
                    json={"type": "external_background_work", "data": data},
                    timeout=_REQUEST_TIMEOUT_S,
                )
            )
        except httpx.HTTPError as exc:
            _logger.warning("background commands not shown (session=%s): %s", session_id, exc)
            return
        if answer.is_server_error or answer.status_code == 429:
            return
        if commands:
            self._shown[session_id] = (commands, now)
        else:
            self._shown.pop(session_id, None)

    def clear(self, session_id: str) -> None:
        """Take the sign away, for one whose own task is being cancelled."""
        if session_id in self._shown:
            self._watches[session_id] = asyncio.create_task(self._clear(session_id))

    async def _clear(self, session_id: str) -> None:
        try:
            await self.show(session_id, [])
        finally:
            self._watches.pop(session_id, None)

    def watch(self, session_id: str) -> None:
        """Follow the commands of *session_id*'s harness from now on, until none is left."""
        self._changed.add(session_id)
        if session_id not in self._watches:
            self._watches[session_id] = asyncio.create_task(self._follow(session_id))

    async def _follow(self, session_id: str) -> None:
        try:
            while session_id in self._changed or session_id in self._shown:
                # First the pause: a recording can come later than the news of the call.
                await asyncio.sleep(_LOOK_S)
                self._changed.discard(session_id)
                await self.show(session_id, await self._list(session_id))
        finally:
            self._watches.pop(session_id, None)

    async def _list(self, session_id: str) -> Commands:
        harness = self._harness(session_id)
        if harness is None:
            return []  # its commands ended with it, or nobody can follow them any more
        try:
            answer = await harness.get(_route(session_id), timeout=_REQUEST_TIMEOUT_S)
            answer.raise_for_status()
        except httpx.HTTPError as exc:
            _logger.warning("background commands not read (session=%s): %s", session_id, exc)
            return self._shown.get(session_id, ([], 0.0))[0]
        commands: Commands = answer.json()["commands"]
        return commands

    def _harness(self, session_id: str) -> httpx.AsyncClient | None:
        if self._processes is None:
            return None
        return self._processes.registered_client(session_id)

    async def move(self, session_id: str, harness: str | None) -> Response:
        """Let the command that *session_id* waits for go on in the background.

        :returns: 200 also when nothing runs, as Claude Code's key does nothing then; 204 when
            this harness cannot do it.
        """
        if harness == "copilot-native":
            from omnigent._fork.copilot_shells import move_in_terminal

            try:
                await asyncio.to_thread(move_in_terminal, session_id)
            except (RuntimeError, OSError) as exc:
                _logger.warning("no command moved (session=%s): %s", session_id, exc)
                return Response(status_code=503)
            return Response(status_code=200)
        # Of the harness processes, only Copilot's SDK can move a command.
        process = self._harness(session_id) if harness == "copilot" else None
        if process is None:
            return Response(status_code=204)
        try:
            answer = await process.post(_route(session_id), timeout=_REQUEST_TIMEOUT_S)
        except httpx.HTTPError as exc:
            _logger.warning("no command moved (session=%s): %s", session_id, exc)
            return Response(status_code=503)
        return Response(status_code=answer.status_code)


_runner: BackgroundCommands | None = None


def runner_commands() -> BackgroundCommands | None:
    """The one of the runner in this process."""
    return _runner


def _route(session_id: str) -> str:
    return f"/v1/sessions/{session_id}/background-commands"
