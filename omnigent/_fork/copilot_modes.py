"""Copilot SDK permission and execution modes: applied, then read back from the runtime."""

from __future__ import annotations

import functools
import logging
import os
import unicodedata
from collections.abc import AsyncGenerator, Awaitable, Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from copilot.session import ExitPlanModeRequest, ExitPlanModeResult

    from omnigent.inner.copilot_executor import CopilotExecutor
    from omnigent.inner.executor import ExecutorEvent

logger = logging.getLogger(__name__)

PERMISSION_MODES = ("manual", "assisted", "allow-all")
EXECUTION_MODES = ("agent", "plan", "autopilot")
# Set at spawn for a session enrolled in the modes; absent for every other session.
EXECUTION_ENV = "HARNESS_COPILOT_EXECUTION_MODE"
# Slash commands that change what a session may do; a turn must not start with one.
MODE_COMMANDS = ("/permissions", "/allow-all", "/yolo", "/autopilot", "/add-dir")
# The SDK calls "agent" interactive.
_SDK_EXECUTION = {"agent": "interactive", "plan": "plan", "autopilot": "autopilot"}


def execution_mode() -> str | None:
    """The execution mode this session was enrolled with, or ``None`` when not enrolled."""
    mode = os.environ.get(EXECUTION_ENV, "").strip()
    return mode if mode in EXECUTION_MODES else None


def enrolled() -> bool:
    """Whether the server enrolled this session in the modes; false with the flag off."""
    return execution_mode() is not None


def requested_permission(executor: CopilotExecutor) -> str | None:
    """The permission mode to apply: allow-all only for an enrolled session, never from a spec."""
    mode = executor._permission_mode
    if mode in ("manual", "assisted") or (mode == "allow-all" and enrolled()):
        return mode
    return None


def _as_read(text: str) -> str:
    """*text* as the CLI would read its start: NFKC, no format characters, no leading space."""
    plain = unicodedata.normalize("NFKC", text)
    return "".join(c for c in plain if unicodedata.category(c) != "Cf").lstrip().lower()


def starts_with_mode_command(text: str) -> bool:
    """Whether *text* starts with a slash command that changes the modes."""
    return _as_read(text).startswith(MODE_COMMANDS)


def starts_with_slash(text: str) -> bool:
    """Whether *text* starts with any slash command."""
    return _as_read(text).startswith("/")


MODE_REFUSAL = (
    "A turn cannot change the permission or execution mode; "
    "they are chosen when the session is created."
)


def wrap_run_turn(
    original: Callable[..., AsyncGenerator[ExecutorEvent, None]],
) -> Callable[..., AsyncGenerator[ExecutorEvent, None]]:
    """Refuse an SDK turn whose prompt starts with a mode-changing slash command."""

    @functools.wraps(original)
    async def run_turn(
        self: CopilotExecutor, messages: list, *args: Any, **kwargs: Any
    ) -> AsyncGenerator[ExecutorEvent, None]:
        from omnigent.inner.copilot_executor import _build_copilot_prompt
        from omnigent.inner.executor import ExecutorError

        if any(
            starts_with_mode_command(_build_copilot_prompt(messages, is_first_turn=first))
            for first in (True, False)
        ):
            yield ExecutorError(message=MODE_REFUSAL)
            return
        turn = original(self, messages, *args, **kwargs)
        try:
            async for event in turn:
                yield event
        finally:
            await turn.aclose()

    return run_turn


def _deny(reason: str) -> dict[str, str]:
    return {"permissionDecision": "deny", "permissionDecisionReason": reason}


def guard_hook(
    executor: CopilotExecutor, hook: Callable[[Any, Any], Awaitable[dict[str, str] | None]]
) -> Callable[[Any, Any], Awaitable[dict[str, str] | None]]:
    """Answer a policy ASK in the hook: the runtime may approve a hook ``ask`` without a card."""
    from omnigent.inner.copilot_tool_hook import hook_policy_input

    async def guarded(hook_input: Any, invocation: Any) -> dict[str, str] | None:
        decision = await hook(hook_input, invocation)
        if not decision or decision.get("permissionDecision") != "ask":
            return decision
        reviewer = executor._elicitation_handler
        if reviewer is None:
            return _deny("Approval required, but no reviewer is available")
        name, arguments = hook_policy_input(hook_input["toolName"], hook_input.get("toolArgs"))
        try:
            approved = await reviewer(name, arguments)
        except Exception:  # noqa: BLE001 - an unanswered card is a refusal
            return _deny("The approval could not be asked")
        # The person approved this call, so the runtime's own review must not ask again.
        return {"permissionDecision": "allow"} if approved else _deny("Denied via approval UI")

    return guarded


def plan_exit_handler(
    executor: CopilotExecutor,
) -> Callable[..., Awaitable[ExitPlanModeResult]]:
    """Ask the user to approve a finished plan through the normal approval card."""

    async def handle(request: ExitPlanModeRequest, _context: dict[str, str]) -> ExitPlanModeResult:
        reviewer = executor._elicitation_handler
        # Autopilot would lift the permission mode the user chose, so it is never picked.
        actions = [a for a in request.get("actions", []) if "autopilot" not in a]
        action = "interactive" if "interactive" in actions else next(iter(actions), None)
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
    mode = requested_permission(executor)
    if mode:
        options["permissions"]["mode"] = mode
    execution = execution_mode()
    # Every call reaches the guard unless the session is manual in agent mode.
    if mode in ("assisted", "allow-all") or execution in ("plan", "autopilot"):
        handlers = options["hooks"]["handlers"]
        handlers["on_pre_tool_use"] = guard_hook(executor, handlers["on_pre_tool_use"])
    if execution is None:
        return
    options["interaction"]["on_exit_plan_mode_request"] = plan_exit_handler(executor)
    profiles = Path(cwd) / ".github" / "agents"
    if profiles.is_dir():
        options["agents"] = {"directories": [str(profiles)]}


async def _require_applied(session: Any, requested: str) -> None:  # type: ignore[explicit-any]
    applied = (await session.rpc.permissions.get_mode()).mode.value
    if applied != requested:
        result = getattr(session, "permission_mode_result", None)
        reason = f" ({result.reason})" if result is not None and result.reason else ""
        raise RuntimeError(
            f"Copilot applied the {applied} permission mode, not {requested}{reason}."
        )


async def verify_session_modes(executor: CopilotExecutor, session: Any) -> None:  # type: ignore[explicit-any]
    """Stop a new enrolled session whose runtime did not apply the requested modes.

    The execution mode can lift the permission mode, so the permission mode is read again
    after it. A session the server did not enrol is left alone.
    """
    execution = execution_mode()
    if execution is None:
        return
    requested = requested_permission(executor)
    if requested:
        await _require_applied(session, requested)
    from copilot.rpc import ModeSetRequest
    from copilot.session_events import SessionMode

    wanted = SessionMode(_SDK_EXECUTION[execution])
    await session.rpc.mode.set(ModeSetRequest(mode=wanted))
    if await session.rpc.mode.get() != wanted:
        raise RuntimeError(f"Copilot did not apply the {execution} execution mode.")
    if requested:
        await _require_applied(session, requested)
    logger.info(
        "copilot sdk session runs with permission mode %s and execution mode %s",
        requested or "default",
        execution,
    )
