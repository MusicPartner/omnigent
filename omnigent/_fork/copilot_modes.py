"""Copilot SDK permission and execution modes: applied, then read back from the runtime."""

from __future__ import annotations

import logging
import os
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from copilot.session import ExitPlanModeRequest, ExitPlanModeResult

    from omnigent.inner.copilot_executor import CopilotExecutor

logger = logging.getLogger(__name__)

PERMISSION_MODES = ("manual", "assisted", "allow-all")
EXECUTION_MODES = ("agent", "plan", "autopilot")
# Set at spawn for a session enrolled in the modes; absent for every other session.
EXECUTION_ENV = "HARNESS_COPILOT_EXECUTION_MODE"
# The SDK calls "agent" interactive.
_SDK_EXECUTION = {"agent": "interactive", "plan": "plan", "autopilot": "autopilot"}


def execution_mode() -> str | None:
    """The execution mode this session was enrolled with, or ``None`` when not enrolled."""
    mode = os.environ.get(EXECUTION_ENV, "").strip()
    return mode if mode in EXECUTION_MODES else None


def _deny(reason: str) -> dict[str, str]:
    return {"permissionDecision": "deny", "permissionDecisionReason": reason}


def guard_allow_all(
    executor: CopilotExecutor, hook: Callable[[Any, Any], Awaitable[dict[str, str] | None]]
) -> Callable[[Any, Any], Awaitable[dict[str, str] | None]]:
    """Answer a policy ASK in the hook, because allow-all auto-approves a hook ``ask``."""
    from omnigent.inner.copilot_tool_hook import hook_policy_input

    async def guarded(hook_input: Any, invocation: Any) -> dict[str, str] | None:
        decision = await hook(hook_input, invocation)
        if not decision or decision.get("permissionDecision") != "ask":
            return decision
        reviewer = executor._elicitation_handler
        if reviewer is None:
            return _deny("Approval required, but no reviewer is available")
        name, arguments = hook_policy_input(hook_input["toolName"], hook_input.get("toolArgs"))
        approved = await reviewer(name, arguments)
        return None if approved else _deny("Denied via Omnigent approval UI")

    return guarded


def plan_exit_handler(
    executor: CopilotExecutor,
) -> Callable[..., Awaitable[ExitPlanModeResult]]:
    """Ask the user to approve a finished plan through the normal approval card."""

    async def handle(request: ExitPlanModeRequest, _context: dict[str, str]) -> ExitPlanModeResult:
        reviewer = executor._elicitation_handler
        # Autopilot would lift the permission mode the user chose, so it is never picked.
        action = next((a for a in request.get("actions", []) if "autopilot" not in a), None)
        if reviewer is None or action is None:
            return {"approved": False, "feedback": "The plan could not be approved here."}
        summary: dict[str, object] = {
            "summary": request.get("summary", ""),
            "plan": request.get("planContent", ""),
        }
        approved = await reviewer("exit_plan_mode", summary)
        if not approved:
            return {"approved": False, "feedback": "The plan was not approved."}
        return {"approved": True, "selectedAction": action}

    return handle


def apply_session_options(
    executor: CopilotExecutor,
    options: dict[str, Any],  # type: ignore[explicit-any]
    cwd: str,
) -> None:
    """Add the permission mode and, when enrolled, plan exit and shared agent profiles."""
    mode = executor._permission_mode
    if mode in PERMISSION_MODES:
        options["permissions"]["mode"] = mode
    if mode == "allow-all":
        handlers = options["hooks"]["handlers"]
        handlers["on_pre_tool_use"] = guard_allow_all(executor, handlers["on_pre_tool_use"])
    if execution_mode() is None:
        return
    options["interaction"]["on_exit_plan_mode_request"] = plan_exit_handler(executor)
    profiles = Path(cwd) / ".github" / "agents"
    if profiles.is_dir():
        options["agents"] = {"directories": [str(profiles)]}


async def _require_permission(session: Any, requested: str) -> None:  # type: ignore[explicit-any]
    applied = (await session.rpc.permissions.get_mode()).mode.value
    if applied != requested:
        result = getattr(session, "permission_mode_result", None)
        reason = f" ({result.reason})" if result is not None and result.reason else ""
        raise RuntimeError(
            f"Copilot applied the {applied} permission mode, not {requested}{reason}."
        )


async def verify_session_modes(executor: CopilotExecutor, session: Any) -> None:  # type: ignore[explicit-any]
    """Stop a new session whose runtime did not apply the requested modes.

    The execution mode can lift the permission mode, so the permission mode is read again
    after it. A session that requested neither is left alone.
    """
    requested = (
        executor._permission_mode if executor._permission_mode in PERMISSION_MODES else None
    )
    execution = execution_mode()
    if requested:
        await _require_permission(session, requested)
    if execution:
        from copilot.rpc import ModeSetRequest
        from copilot.session_events import SessionMode

        wanted = SessionMode(_SDK_EXECUTION[execution])
        await session.rpc.mode.set(ModeSetRequest(mode=wanted))
        if await session.rpc.mode.get() != wanted:
            raise RuntimeError(f"Copilot did not apply the {execution} execution mode.")
        if requested:
            await _require_permission(session, requested)
    if requested or execution:
        logger.info(
            "copilot sdk session runs with permission mode %s and execution mode %s",
            requested or "default",
            execution or "default",
        )
