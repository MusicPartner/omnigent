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


def _form_elicitation_handler(original: Any, module: Any) -> None:
    """The adapter gives its form bridge to an executor that has this name and no value."""


register(
    Patch(
        _EXECUTOR,
        "_CodexAppServerSession._note_native_activity",
        _note_native_activity,
        "c8f15e3125e77bb8",
        "reply to the app-server's user-input and unknown requests",
    )
)
register(
    Patch(
        _EXECUTOR,
        "CodexExecutor._form_elicitation_handler",
        _form_elicitation_handler,
        None,
        "show Codex's questions, also those without choices",
        create=True,
    )
)
