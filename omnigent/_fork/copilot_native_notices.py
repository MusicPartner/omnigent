"""What the model of a Copilot terminal is told beside a prompt, as Claude Code's terminal is.

Copilot adds the ``additionalContext`` of its prompt hook to the prompt. The runner answers that
hook itself, so the notes wait here in memory: who wrote a message, that the host restarted, and
the project's text when it changed since Copilot started.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Awaitable, Callable
from typing import Any

from omnigent._fork.copilot_native_state import PLAIN_TEXT_MARK
from omnigent.harnesses.cursor_native.bridge import FORK_HISTORY_OPEN_TAG
from omnigent.inner.native_attachments import framework_notices

# What the executor types in front of a person's text.
_IN_FRONT = ("[Attach", FORK_HISTORY_OPEN_TAG)
_MAX_WAITING = 8

_Applied = tuple[dict[str, Any], str | None]


def _squeezed(text: str) -> str:
    """*text* without white space, which a terminal can change."""
    return "".join(text.replace(PLAIN_TEXT_MARK, "").split())


class PromptNotes:
    """The notes that wait for the prompts of one Copilot session."""

    def __init__(self, session_id: str) -> None:
        self._session_id = session_id
        self._waiting: deque[tuple[str, str]] = deque(maxlen=_MAX_WAITING)

    def keep(self, text: str, notes: list[str]) -> None:
        """Keep *notes* for the prompt that brings the message *text*."""
        self._waiting.append((_squeezed(text), "\n\n".join(notes)))

    def take(self, prompt: str) -> str:
        """Return what the model has to know beside *prompt*, once.

        A prompt that a person typed in the terminal never gets the notes of a web message.
        """
        from omnigent.runner import session_instructions

        found = []
        shown = _squeezed(prompt)
        for waiting in list(self._waiting):
            before = shown.removesuffix(waiting[0])
            if shown.endswith(waiting[0]) and (not before or before.startswith(_IN_FRONT)):
                # Copilot takes prompts in order, so an earlier message did not arrive.
                while self._waiting.popleft() != waiting:
                    pass
                found.append(waiting[1])
                break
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
    :returns: The message and the name of the notice it carries. Without one the notice waits
        for the next message.
    """
    from omnigent._fork.copilot_native_approvals import hooks_of
    from omnigent.harnesses.copilot_native import bridge

    hooks = hooks_of(bridge.bridge_dir_for_session_id(session_id))
    if hooks is None:
        return body, None
    body, carried = await add_notice()
    content = _message(body)
    if notes := framework_notices(content):
        hooks.prompt_notes.keep(_text(content), notes)
    return body, carried
