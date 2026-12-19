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
MODE = "omnigent.copilot_permission_mode"


def copilot_env(
    labels: Mapping[str, str] | None, harness: str | None, env: dict[str, str] | None
) -> dict[str, str] | None:
    """Forward the user's selection only to the intended harness."""
    if (
        labels
        and harness
        and COPILOT.get(labels.get(LABEL, "")) == harness
        and labels.get(MODE) in ("manual", "assisted")
    ):
        return {**(env or {}), f"HARNESS_{harness.upper()}_PERMISSION_MODE": labels[MODE]}
    return env


def review_labels(
    harness: str | None,
    raw_harness: str | None,
    mode: str | None,
    args: list[str] | None,
    labels: Mapping[str, str],
) -> dict[str, str]:
    """Retain the ACP slug lost during canonicalization; never infer a Copilot mode."""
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
    if harness in COPILOT and mode in ("manual", "assisted"):
        if args is not None:
            raise OmnigentError(
                "Choose permission_mode without terminal_launch_args", code=ErrorCode.INVALID_INPUT
            )
        return {LABEL: harness, MODE: mode}
    return {}


def _reserve(
    original: Callable[[Iterable[str]], None], _module: object
) -> Callable[[Iterable[str]], None]:
    def reject(keys: Iterable[str]) -> None:
        from omnigent.errors import ErrorCode, OmnigentError

        present = set(keys)
        if {LABEL, MODE} & present:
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
        if harness in COPILOT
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
