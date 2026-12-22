"""Answer the Codex SDK app-server's questions and unknown requests (all platforms).

The executor starts threads with ``approvalPolicy: "never"`` and answers only
``item/tool/call``; a ``requestUserInput`` request used to stay queued until the
turn timed out. The logic lives in :mod:`omnigent.inner.codex_sdk_question`.
"""

# ruff: noqa: ARG001

from __future__ import annotations

from typing import Any

from omnigent._fork.patches import Patch, register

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


def _ask_question_handler(original: Any, module: Any) -> Any:
    # The runtime adapter installs its question bridge on executors with this attribute.
    return None


def _exposes_question_tool(original: Any, module: Any) -> Any:
    return True


register(
    Patch(
        _EXECUTOR,
        "CodexExecutor._ask_question_handler",
        _ask_question_handler,
        None,
        "receive the adapter's question-card bridge",
        create=True,
    )
)
register(
    Patch(
        _EXECUTOR,
        "CodexExecutor.exposes_question_tool",
        _exposes_question_tool,
        None,
        "append the question-tool instruction: every thread enables request_user_input",
        create=True,
    )
)
