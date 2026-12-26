"""Deny a native Codex tool call whose policies cannot be asked (all platforms).

Upstream answers ``ask`` then. Codex reports that answer as unsupported and runs the call.
"""

# ruff: noqa: ARG001

from __future__ import annotations

import functools
from typing import Any

from omnigent._fork.patches import Patch, register

UNAVAILABLE_REASON = (
    "Omnigent's policies cannot be reached, so this call was stopped. "
    "Try again when the server is back."
)


def _deny_instead_of_ask(original: Any, module: Any) -> Any:
    @functools.wraps(original)
    def fail_ask_hook_output(
        hook_event: str, detail: str | None = None
    ) -> dict[str, object] | None:
        output: dict[str, Any] | None = original(hook_event, detail)
        answer = (output or {}).get("hookSpecificOutput", {})
        if answer.get("permissionDecision") != "ask":
            return output
        reason = f"{UNAVAILABLE_REASON} Detail: {detail}" if detail else UNAVAILABLE_REASON
        denied = {"permissionDecision": "deny", "permissionDecisionReason": reason}
        return {"hookSpecificOutput": {**answer, **denied}}

    return fail_ask_hook_output


register(
    Patch(
        "omnigent.harnesses.codex_native.hook",
        "fail_ask_hook_output",
        _deny_instead_of_ask,
        "6ba8a693c2103713",
        "deny a call whose policies cannot be asked; Codex runs it after an ask",
    )
)
