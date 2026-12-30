"""Copilot SDK permission and execution modes: applied, then read back from the runtime."""

from __future__ import annotations

import dataclasses
import functools
import logging
import os
import unicodedata
from collections.abc import AsyncGenerator, Awaitable, Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from copilot.session import ExitPlanModeRequest, ExitPlanModeResult

    from omnigent.inner.copilot_executor import CopilotExecutor, _CopilotSessionState
    from omnigent.inner.executor import ExecutorEvent

logger = logging.getLogger(__name__)

PERMISSION_MODES = ("manual", "assisted", "allow-all")
EXECUTION_MODES = ("agent", "plan", "autopilot")
# The labels that hold a session's choice. Only the server sets them.
LABEL = "omnigent.unattended_harness"
# Keep the persisted key for mixed-version sessions. Only Copilot forwards it to a CLI.
MODE = "omnigent.copilot_permission_mode"
EXECUTION = "omnigent.copilot_execution_mode"
# Set at spawn for a session enrolled in the modes; blank for every other Copilot session.
EXECUTION_ENV = "HARNESS_COPILOT_EXECUTION_MODE"
# Slash commands that change what a session may do, or move it to a folder that nobody checked;
# a turn must not start with one.
MODE_COMMANDS = (
    *("/permissions", "/allow-all", "/yolo", "/autopilot", "/fleet"),
    *("/add-dir", "/cwd", "/cd"),
)
# The SDK calls "agent" interactive.
_SDK_EXECUTION = {"agent": "interactive", "plan": "plan", "autopilot": "autopilot"}


def execution_mode() -> str | None:
    """The execution mode this session was enrolled with, or ``None`` when not enrolled."""
    mode = os.environ.get(EXECUTION_ENV, "").strip()
    return mode if mode in EXECUTION_MODES else None


def enrolled() -> bool:
    """Whether the server enrolled this session in the modes."""
    return execution_mode() is not None


def applicable_permission(mode: str | None) -> str | None:
    """The permission mode to apply: allow-all only for an enrolled session, never from a spec."""
    if mode in ("manual", "assisted") or (mode == "allow-all" and enrolled()):
        return mode
    return None


# The CLI reads a slash command at the very start of a prompt, so only the start is checked.
_HEAD_CHARS = 64


def prompt_head(text: str) -> str:
    """The start of *text* as the CLI reads it: no leading space or format characters, NFKC."""
    start = 0
    while start < len(text) and (
        text[start].isspace() or unicodedata.category(text[start]) == "Cf"
    ):
        start += 1
    head = unicodedata.normalize("NFKC", text[start : start + _HEAD_CHARS])
    head = "".join(char for char in head if unicodedata.category(char) != "Cf")
    return head.lstrip().lower()


def starts_with_mode_command(text: str) -> bool:
    """Whether *text* starts with a slash command that changes the modes."""
    return prompt_head(text).startswith(MODE_COMMANDS)


def starts_with_slash(text: str) -> bool:
    """Whether *text* starts with any slash command."""
    return prompt_head(text).startswith("/")


MODE_REFUSAL = (
    "A turn cannot change the permission mode, the execution mode or the folder; "
    "they are chosen when the session is created."
)


async def _summary_as_answer(
    turn: AsyncGenerator[ExecutorEvent, None],
) -> AsyncGenerator[ExecutorEvent, None]:
    """Give a turn that answered only by completing its task that summary as its answer.

    Autopilot can end with ``task_complete`` and no message, and the summary would then
    show only in a collapsed tool row.
    """
    from omnigent.inner.executor import TextChunk, ToolCallRequest, TurnComplete

    said, summary = False, ""
    try:
        async for event in turn:
            if isinstance(event, TextChunk):
                said = said or bool(event.text.strip())
            elif isinstance(event, ToolCallRequest) and event.name == "task_complete":
                summary = str(event.args.get("summary") or "").strip()
            elif isinstance(event, TurnComplete) and summary and not (said or event.response):
                yield TextChunk(text=summary)
                event = dataclasses.replace(event, response=summary)
            yield event
    finally:
        await turn.aclose()


def wrap_run_turn(
    original: Callable[..., AsyncGenerator[ExecutorEvent, None]],
) -> Callable[..., AsyncGenerator[ExecutorEvent, None]]:
    """Refuse a turn that starts with a mode-changing command in an enrolled SDK session.

    Every other turn runs, and keeps a summary that is its only answer.
    """

    @functools.wraps(original)
    async def run_turn(
        self: CopilotExecutor, messages: list, *args: Any, **kwargs: Any
    ) -> AsyncGenerator[ExecutorEvent, None]:
        import asyncio

        from omnigent._fork.copilot_mode_report import with_mode_reports
        from omnigent.inner.copilot_executor import _latest_user_text
        from omnigent.inner.copilot_hook_switch import HOOK_NOT_RUN
        from omnigent.inner.executor import ExecutorError, TurnComplete
        from omnigent.onboarding.copilot_refused_token import (
            explain_token_refusal,
            note_accepted,
            token_mark,
        )

        # On a connection the model calls use the connection's key.
        token = self._github_token if self._managed_provider is None else None
        # The system prompt travels apart from the prompt, so the latest user text starts it.
        if enrolled() and starts_with_mode_command(_latest_user_text(messages)):
            yield ExecutorError(message=MODE_REFUSAL)
            return
        turn = with_mode_reports(
            _summary_as_answer(original(self, messages, *args, **kwargs)),
            self,
            lambda: _shown_mode(self),
        )
        try:
            async for event in turn:
                if isinstance(event, ExecutorError) and self._sdk.hooks_missing:
                    # Its own words, and not tried again: the same hooks would be missing.
                    event = ExecutorError(message=HOOK_NOT_RUN)
                elif isinstance(event, ExecutorError) and token:
                    message = await asyncio.to_thread(explain_token_refusal, event.message, token)
                    event = dataclasses.replace(event, message=message)
                elif isinstance(event, TurnComplete):
                    note_accepted(token_mark(token))
                yield event
        finally:
            await turn.aclose()

    return run_turn


def _deny(reason: str) -> dict[str, str]:
    return {"permissionDecision": "deny", "permissionDecisionReason": reason}


def guard_hook(
    executor: CopilotExecutor, hook: Callable[[Any, Any], Awaitable[dict[str, str] | None]]
) -> Callable[[Any, Any], Awaitable[dict[str, str] | None]]:
    """Answer a policy ASK in the hook: the runtime may approve a hook ``ask`` without a card.

    The whole call, policy evaluation included, is bounded: an abandoned card is a denial,
    not a turn that waits for the policy's own 24 h limit.
    """
    from omnigent.inner import acp_copilot_policy_hook
    from omnigent.inner.copilot_tool_hook import REPOSITORY_ASK, hook_policy_input

    async def decide(hook_input: Any, invocation: Any) -> dict[str, str] | None:
        decision = await hook(hook_input, invocation)
        # The policies allow a call that only the repository's hooks make us ask about, so
        # Copilot's own mode decides it.
        if decision is REPOSITORY_ASK or not decision or decision["permissionDecision"] != "ask":
            return decision
        reviewer = executor._elicitation_handler
        if reviewer is None:
            return _deny("Approval required, but no reviewer is available")
        name, arguments = hook_policy_input(hook_input["toolName"], hook_input.get("toolArgs"))
        # The person approved this call, so the runtime's own review must not ask again.
        if await reviewer(name, arguments):
            return {"permissionDecision": "allow"}
        return _deny("Denied via approval UI")

    async def guarded(hook_input: Any, invocation: Any) -> dict[str, str] | None:
        import asyncio

        try:
            async with asyncio.timeout(acp_copilot_policy_hook.GATE_REVIEW_SECONDS):
                return await decide(hook_input, invocation)
        except Exception:  # noqa: BLE001 - a late or failed approval is a refusal
            return _deny("The approval was not answered in time")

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
    mode = applicable_permission(executor._sdk.permission_mode)
    if mode:
        options["permissions"]["mode"] = mode
    executor._sdk.reviews_calls = mode != "allow-all"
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
            f"GitHub Copilot applied the {applied} permission mode, not {requested}{reason}."
        )


def _follow_execution(executor: CopilotExecutor, session: Any, execution: str) -> None:  # type: ignore[explicit-any]
    """Keep the execution mode that the runtime last reported, *execution* until it does."""
    from omnigent.inner.copilot_executor import _event_data

    names = {sdk: name for name, sdk in _SDK_EXECUTION.items()}
    executor._sdk.execution = execution

    def note(event: Any) -> None:  # type: ignore[explicit-any]
        changed = str(getattr(event, "type", "")).endswith("SESSION_MODE_CHANGED")
        if changed and not getattr(event, "agent_id", None):
            mode = str(_event_data(event).get("newMode"))
            executor._sdk.execution = names.get(mode, executor._sdk.execution)

    session.on(note)


def _shown_mode(executor: CopilotExecutor) -> str | None:
    """The mode to show for an enrolled session, by the runtime's last report."""
    from omnigent._fork.copilot_mode_report import shown_mode

    execution = executor._sdk.execution
    permission = applicable_permission(executor._sdk.permission_mode) or PERMISSION_MODES[0]
    return shown_mode(permission, execution) if execution else None


async def verify_session_modes(  # type: ignore[explicit-any]
    executor: CopilotExecutor, session: Any, *, plan_left: bool = False
) -> None:
    """Stop an enrolled session whose runtime did not apply the requested modes.

    The execution mode can lift the permission mode, so the permission mode is read again
    after it. A session the server did not enrol is left alone.

    :param plan_left: An approved plan already goes on in agent mode, so do not plan again.
    """
    execution = execution_mode()
    if execution is None:
        return
    if plan_left:
        execution = "agent"
    requested = applicable_permission(executor._sdk.permission_mode)
    if requested:
        await _require_applied(session, requested)
    from copilot.rpc import ModeSetRequest
    from copilot.session_events import SessionMode

    wanted = SessionMode(_SDK_EXECUTION[execution])
    await session.rpc.mode.set(ModeSetRequest(mode=wanted))
    if await session.rpc.mode.get() != wanted:
        raise RuntimeError(f"GitHub Copilot did not apply the {execution} execution mode.")
    if requested:
        await _require_applied(session, requested)
    _follow_execution(executor, session, execution)
    logger.info(
        "copilot sdk session runs with permission mode %s and execution mode %s",
        requested or "default",
        execution,
    )


def wrap_token_refresh(original: Callable[..., Awaitable[None]]) -> Callable[..., Awaitable[None]]:
    """Give an enrolled session its modes again when a new token made it resume.

    A resume restores the permission mode from the session's history, which can be looser
    than the one chosen; the runtime clears that before the chosen mode is set.
    """

    @functools.wraps(original)
    async def refresh(self: CopilotExecutor, state: _CopilotSessionState, model: str) -> None:
        from omnigent.inner.copilot_sdk_session import SessionStopped

        before: Any = state.session  # type: ignore[explicit-any]
        plan_left = False
        if execution_mode() == "plan" and state.token_minted_at is not None:
            plan_left = (await before.rpc.mode.get()).value == _SDK_EXECUTION["agent"]
        await original(self, state, model)
        if state.closed:
            raise SessionStopped
        resumed: Any = state.session  # type: ignore[explicit-any]
        if resumed is before or not enrolled():
            return
        await resumed.rpc.permissions.clear_resume_escalation()
        if requested := applicable_permission(self._sdk.permission_mode):
            from copilot.rpc import PermissionsSetModeRequest
            from copilot.session_events import PermissionMode

            await resumed.rpc.permissions.set_mode(
                PermissionsSetModeRequest(mode=PermissionMode(requested))
            )
        await verify_session_modes(self, resumed, plan_left=plan_left)

    return refresh
