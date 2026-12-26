"""Stop a native Codex tool call whose policies cannot be asked (all platforms).

Upstream answers ``ask`` then. Codex reports that answer as unsupported and runs the call. It
also runs the call when the hook crashes, times out or prints broken JSON, unless the hook says
``onFailure: block``. Codex reads that key from 0.173 and ignores it before.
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


def _block_on_failure(original: Any, module: Any) -> Any:
    @functools.wraps(original)
    def _codex_policy_hooks_settings(*args: Any, **kwargs: Any) -> dict[str, Any]:
        settings: dict[str, Any] = original(*args, **kwargs)
        # The events share one hook object, and a failure after the tool ran has nothing to stop.
        for group in settings["hooks"]["PreToolUse"]:
            group["hooks"] = [{**hook, "onFailure": "block"} for hook in group["hooks"]]
        return settings

    return _codex_policy_hooks_settings


register(
    Patch(
        "omnigent.harnesses.codex_native.hook",
        "fail_ask_hook_output",
        _deny_instead_of_ask,
        "6ba8a693c2103713",
        "deny a call whose policies cannot be asked; Codex runs it after an ask",
    )
)
register(
    Patch(
        "omnigent.harnesses.codex_native.app_server",
        "_codex_policy_hooks_settings",
        _block_on_failure,
        "4f91b12543c52e8c",
        "stop a call when the policy hook itself fails; Codex runs it otherwise",
    )
)
