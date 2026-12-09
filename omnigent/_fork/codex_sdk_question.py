"""Answer the Codex SDK app-server's questions and unknown requests (all platforms).

The executor starts threads with ``approvalPolicy: "never"`` and answers only
``item/tool/call``; a ``requestUserInput`` request used to stay queued until the
turn timed out. The logic lives in :mod:`omnigent.inner.codex_sdk_question`.
"""

# ruff: noqa: ARG001

from __future__ import annotations

from typing import Any

from omnigent._fork.patches import Patch, register

# Models sometimes print a multiple-choice question as plain text even when a
# question tool is listed, so no question card reaches the user. Appended by
# harnesses that expose such a tool (Codex SDK, ACP); the wording is conditional.
USER_QUESTION_TOOL_INSTRUCTION = (
    "Asking the user: when you need the user to choose between options or "
    "answer a question and you have a question tool (for example "
    "request_user_input, ask_user_question or AskUserQuestion), call that tool instead of writing "
    "the question and its options as plain text in your reply. Plain-text "
    "questions are only for when no such tool is available."
)

_EXECUTOR = "omnigent.inner.codex_executor"


def _note_native_activity(original: Any, module: Any) -> Any:
    from omnigent.inner import codex_sdk_question

    return codex_sdk_question.wrap_note_native_activity(original)


register(
    Patch(
        _EXECUTOR,
        "_CodexAppServerSession._note_native_activity",
        _note_native_activity,
        "c8f15e3125e77bb8",
        "reply to the app-server's user-input and unknown requests",
    )
)
