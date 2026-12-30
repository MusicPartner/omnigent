"""What the model of a Copilot terminal is told beside a prompt, as Claude Code's terminal is.

Copilot adds the ``additionalContext`` of its prompt hook to the prompt. The runner answers that
hook itself, so the notes wait here in memory: who wrote a message, that the host restarted, and
the project's text when it changed since Copilot started.
"""

from __future__ import annotations

import threading
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from omnigent._fork.copilot_native_state import PLAIN_TEXT_MARK
from omnigent.harnesses.cursor_native.bridge import FORK_HISTORY_OPEN_TAG
from omnigent.inner.native_attachments import framework_notices

# What the executor types in front of a person's text, without white space.
_IN_FRONT = ("[Attach", "[Thepicture", FORK_HISTORY_OPEN_TAG)
_MAX_WAITING = 8

_Applied = tuple[dict[str, Any], str | None]


def _squeezed(text: str) -> str:
    """*text* without white space, which a terminal can change."""
    return "".join(text.replace(PLAIN_TEXT_MARK, "").split())


@dataclass(eq=False)
class _Waiting:
    """A web message whose prompt has not come.

    :ivar stop: The last Stop before it was sent: a later one empties Copilot's queue.
    :ivar delivered: Copilot has it, at least in its queue.
    """

    text: str
    notes: str
    stop: str
    delivered: bool = False


class PromptNotes:
    """The notes that wait for the prompts of one Copilot session."""

    def __init__(self, session_id: str) -> None:
        self._session_id = session_id
        self._waiting: deque[_Waiting] = deque(maxlen=_MAX_WAITING)
        # A hook takes notes on a thread of its own.
        self._lock = threading.Lock()

    def _last_stop(self) -> str:
        from omnigent._fork.copilot_native_pane import _last_stop
        from omnigent.harnesses.copilot_native import bridge

        return _last_stop(bridge.bridge_dir_for_session_id(self._session_id))

    def keep(self, text: str, notes: list[str]) -> None:
        """Keep *notes* for the prompt that brings the message *text*.

        Also without notes, so that the message does not get those of an equal one.
        """
        # The runner sends one message at a time, so the former one failed without a word.
        self.forget(delivered=False)
        message = _Waiting(_squeezed(text), "\n\n".join(notes), self._last_stop())
        with self._lock:
            self._waiting.append(message)

    def sent(self) -> None:
        """Note that the last message reached Copilot."""
        with self._lock:
            for message in self._waiting:
                message.delivered = True

    def forget(self, *, delivered: bool) -> None:
        """Forget the messages that reached Copilot, or the one that did not."""
        with self._lock:
            kept = [each for each in self._waiting if each.delivered != delivered]
            self._waiting.clear()
            self._waiting.extend(kept)

    def _notes_of(self, prompt: str) -> str:
        shown, stop = _squeezed(prompt), self._last_stop()
        with self._lock:
            messages = [each for each in self._waiting if each.stop == stop]
            for at, message in enumerate(messages):
                before = shown.removesuffix(message.text)
                if shown.endswith(message.text) and (not before or before.startswith(_IN_FRONT)):
                    # Copilot takes prompts in order, so an earlier message did not arrive.
                    self._waiting.clear()
                    self._waiting.extend(messages[at + 1 :])
                    return message.notes
        return ""

    def take(self, prompt: str) -> str:
        """Return what the model has to know beside *prompt*, once.

        A prompt that a person typed in the terminal never gets the notes of a web message.
        """
        from omnigent.runner import session_instructions

        found = [notes] if (notes := self._notes_of(prompt)) else []
        # Read first: a text that changes meanwhile is sent once more, never left out.
        latest = session_instructions.latest_session_instructions(self._session_id)
        if update := session_instructions.session_instructions_update(self._session_id):
            session_instructions.remember_given_instructions(self._session_id, latest)
            found.append(update)
        return "\n\n".join(found)


def _message(body: dict[str, Any]) -> Any:
    """The content of the person's message in the runner's event *body*."""
    content = body.get("content")
    for item in reversed(content if isinstance(content, list) else []):
        if isinstance(item, dict) and item.get("role") == "user":
            return item.get("content")
    return content


def _text(content: Any) -> str:
    if isinstance(content, str):
        return content
    blocks = [block for block in content or () if isinstance(block, dict)]
    return "\n\n".join(
        block["text"]
        for block in blocks
        if block.get("type") in ("input_text", "text") and isinstance(block.get("text"), str)
    )


def is_command(body: dict[str, Any]) -> bool:
    """Whether the message is a slash command, which Copilot runs without asking the model."""
    return _text(_message(body)).lstrip().startswith("/")


async def keep_for_prompt(
    session_id: str, body: dict[str, Any], add_notice: Callable[[], Awaitable[_Applied]]
) -> _Applied:
    """Let the terminal's prompt hook hand over the notes of the message in *body*.

    :param add_notice: Adds the pending notice about the host, and names it.
    :returns: The message and the name of the notice it carries, empty for none. Without a
        terminal it is ``None``, and the notice waits for the next message.
    """
    from omnigent._fork.copilot_native_approvals import hooks_of
    from omnigent._fork.copilot_native_status import turn_is_open
    from omnigent.harnesses.copilot_native import bridge

    hooks = hooks_of(bridge.bridge_dir_for_session_id(session_id))
    if hooks is None:
        return body, None
    body, carried = await add_notice()
    content = _message(body)
    # As Claude Code: nobody is named for a message sent during a turn. It waits in Copilot's
    # queue, where a person can delete it, and an equal later one would get its name.
    notes = framework_notices(content, written=not turn_is_open(session_id))
    hooks.prompt_notes.keep(_text(content), notes)
    # Not ``None``, with which the runner would not tell ``note_delivery`` how it ends.
    return body, carried or ""


def note_delivery(session_id: str, event: dict[str, Any]) -> None:
    """Learn from the end of the runner's turn whether its message reached the terminal."""
    from omnigent._fork.copilot_native_approvals import hooks_of
    from omnigent.harnesses.copilot_native import bridge

    hooks = hooks_of(bridge.bridge_dir_for_session_id(session_id))
    if hooks is None:
        return
    if event.get("type") == "response.completed":
        hooks.prompt_notes.sent()
    elif event.get("type") in ("response.failed", "response.cancelled"):
        hooks.prompt_notes.forget(delivered=False)
