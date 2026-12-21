"""Session-scoped automatic review and policy feedback."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from typing import TYPE_CHECKING

from omnigent._fork.patches import Patch, register

if TYPE_CHECKING:
    from omnigent.entities import Conversation
    from omnigent.policies.types import PolicyResult
    from omnigent.server.feature_flags import FeatureFlags

LABEL = "omnigent.unattended_harness"
COPILOT = {"copilot": "copilot", "acp:copilot-cli": "acp"}
# Keep the persisted key for mixed-version sessions. Only Copilot forwards it to a CLI.
MODE = "omnigent.copilot_permission_mode"
EXECUTION = "omnigent.copilot_execution_mode"
REVIEW_MODES = ("manual", "assisted")
# Modes beyond review, per harness slug. Policy ASK still raises a card in each.
EXTRA_MODES = {"copilot": ("allow-all",), "acp:copilot-cli": ("allow-all",)}


def _modes(harness: str) -> tuple[str, ...]:
    return (*REVIEW_MODES, *EXTRA_MODES.get(harness, ()))


def _has_review_picker(harness: str) -> bool:
    return harness in ("copilot", "claude-sdk", "codex") or (
        harness.startswith("acp:") and len(harness) > 4
    )


def copilot_env(
    labels: Mapping[str, str] | None, harness: str | None, env: dict[str, str] | None
) -> dict[str, str] | None:
    """Forward the user's selection only to the intended harness."""
    if (
        labels
        and harness
        and COPILOT.get(labels.get(LABEL, "")) == harness
        and labels.get(MODE) in _modes(labels[LABEL])
    ):
        return {**(env or {}), f"HARNESS_{harness.upper()}_PERMISSION_MODE": labels[MODE]}
    return env


def review_labels(
    harness: str | None,
    raw_harness: str | None,
    mode: str | None,
    args: list[str] | None,
    labels: Mapping[str, str],
    execution_mode: str | None = None,
) -> dict[str, str]:
    """Keep the ACP slug and require explicit review selection outside native sessions."""
    from omnigent.errors import ErrorCode, OmnigentError
    from omnigent.server.scheduled.fire import launch_args_skip_approval
    from omnigent.server.scheduled.harness_settings import CODEX_NATIVE_BYPASS_SANDBOX_LABEL_KEY

    if (
        launch_args_skip_approval(args or [], harness=harness)
        or labels.get(CODEX_NATIVE_BYPASS_SANDBOX_LABEL_KEY) == "1"
        or any(arg.startswith("--allow-all") or arg == "--yolo" for arg in args or ())
    ):
        raise OmnigentError(
            "A session cannot skip permission checks", code=ErrorCode.INVALID_INPUT
        )
    if harness in ("claude-native", "codex-native"):
        return {LABEL: harness}
    if harness == "acp":
        harness = raw_harness
    selected: dict[str, str] = {}
    if harness and _has_review_picker(harness) and mode in _modes(harness):
        if args is not None:
            raise OmnigentError(
                "Choose permission_mode without terminal_launch_args", code=ErrorCode.INVALID_INPUT
            )
        selected = {LABEL: harness, MODE: mode}
    if execution_mode is not None:
        selected = {**selected, **execution_label(harness, execution_mode)}
    return selected


def execution_label(
    harness: str | None, execution_mode: str, labels: Mapping[str, str] | None = None
) -> dict[str, str]:
    """The server-owned label for a Copilot execution mode, or an error for any other session.

    A running session that reported its capabilities only accepts the modes it offered.
    """
    from omnigent._fork.copilot_capabilities import offered_execution_modes
    from omnigent._fork.copilot_modes import EXECUTION_MODES
    from omnigent.errors import ErrorCode, OmnigentError

    if harness not in COPILOT:
        raise OmnigentError(
            "execution_mode is only supported for Copilot sessions", code=ErrorCode.INVALID_INPUT
        )
    if execution_mode not in EXECUTION_MODES:
        raise OmnigentError(
            f"execution_mode must be one of {list(EXECUTION_MODES)}", code=ErrorCode.INVALID_INPUT
        )
    offered = offered_execution_modes(labels or {})
    if offered is not None and execution_mode not in offered:
        raise OmnigentError(
            f"This Copilot session offers execution modes {list(offered)}, not {execution_mode!r}",
            code=ErrorCode.INVALID_INPUT,
        )
    return {EXECUTION: execution_mode}


def _reserve(
    original: Callable[[Iterable[str]], None], _module: object
) -> Callable[[Iterable[str]], None]:
    def reject(keys: Iterable[str]) -> None:
        from omnigent.errors import ErrorCode, OmnigentError
        from omnigent.native.bridge_labels import (
            CLAUDE_NATIVE_BRIDGE_ID_LABEL_KEY,
            CODEX_NATIVE_BRIDGE_ID_LABEL_KEY,
        )

        # A native /clear successor copies its predecessor's labels; drop these, never enrol.
        if isinstance(keys, dict) and (
            CLAUDE_NATIVE_BRIDGE_ID_LABEL_KEY in keys or CODEX_NATIVE_BRIDGE_ID_LABEL_KEY in keys
        ):
            keys.pop(LABEL, None)
            keys.pop(MODE, None)
            keys.pop(EXECUTION, None)
        present = set(keys)
        if {LABEL, MODE, EXECUTION} & present:
            raise OmnigentError("Unattended review is server-owned", code=ErrorCode.INVALID_INPUT)
        original(present)

    return reject


register(
    Patch(
        "omnigent.session_level_cap",
        "reject_level_cap_labels",
        _reserve,
        "fafed520da52ffbd",
        "clients and policies cannot opt in through labels",
    )
)


def denial_body(session: Conversation, feedback: str) -> dict[str, object]:
    body: dict[str, object] = {"result": "POLICY_ACTION_DENY", "reason": feedback}
    harness = session.labels[LABEL]
    if harness.startswith("acp:") and harness not in COPILOT:
        body["data"] = {"unattended_rejection": True}
    return body


def reject_ask(
    flags: FeatureFlags, session: Conversation, tool: str, result: PolicyResult, phase: str
) -> str | None:
    """Reject without applying any of the ASK's deferred writes or interrupting the turn."""
    from omnigent.server.feature_flags import Feature

    if not flags.enabled(Feature.UNATTENDED_SESSIONS):
        return None
    harness = session.labels.get(LABEL)
    if not harness:
        return None
    from omnigent.server.scheduled.harness_settings import session_permission_mode

    permission_mode = (
        session.labels.get(MODE)
        if _has_review_picker(harness)
        else session_permission_mode(session, harness)
    )
    if permission_mode not in ("auto", "assisted", "approve-for-me"):
        return None
    from omnigent.server.routes._sessions.helpers import session_stream

    session_id = session.id

    reason = result.reason or "Approval required"
    if result.ask_kind == "unanalysable":
        reason = f"{reason} Please rewrite the command in a checkable form."
    session_stream.publish(
        session_id,
        {
            "type": "response.policy_denied",
            "conversation_id": session_id,
            "phase": phase,
            "tool": tool,
            "kind": result.ask_kind,
            "mode": permission_mode,
            "reason": f"{tool} ({result.ask_kind}, {permission_mode}): {reason}",
        },
    )
    return reason
