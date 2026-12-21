"""Copilot execution modes (agent, plan, autopilot), independent of the permission mode."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from copilot.session import ExitPlanModeRequest, ExitPlanModeResult

logger = logging.getLogger(__name__)

EXECUTION_MODES = ("agent", "plan", "autopilot")
# The SDK calls "agent" interactive.
_SDK_NAMES = {"agent": "interactive", "plan": "plan", "autopilot": "autopilot"}
SDK_TO_EXECUTION = {sdk: mode for mode, sdk in _SDK_NAMES.items()}
ACP_MODE_OPTION = "mode"
ACP_MODE_PREFIX = "https://agentclientprotocol.com/protocol/session-modes#"


def requested_mode(config: Any) -> str | None:  # type: ignore[explicit-any]
    """The execution mode the server sent with this turn, if any."""
    mode = ((config.extra if config else None) or {}).get("execution_mode")
    return mode if mode in EXECUTION_MODES else None


async def apply_sdk_mode(state: Any, config: Any) -> None:  # type: ignore[explicit-any]
    """Switch an SDK session to the turn's execution mode once, and verify it took effect."""
    mode = requested_mode(config)
    if mode is None or mode == state.execution_mode:
        return
    from copilot.rpc import ModeSetRequest
    from copilot.session_events import SessionMode

    wanted = SessionMode(_SDK_NAMES[mode])
    await state.session.rpc.mode.set(ModeSetRequest(mode=wanted))
    if await state.session.rpc.mode.get() != wanted:
        raise RuntimeError(f"Copilot did not confirm the {mode} execution mode.")
    state.execution_mode = mode
    logger.info("copilot sdk session runs in %s execution mode", mode)


def plan_exit_handler(executor: Any) -> Callable[..., Awaitable[ExitPlanModeResult]]:  # type: ignore[explicit-any]
    """Ask the user to approve a finished plan through the normal approval card."""

    async def handle(request: ExitPlanModeRequest, _context: dict[str, str]) -> ExitPlanModeResult:
        asker = executor._elicitation_handler
        # Autopilot would lift the permission mode the user chose, so it is never picked.
        action = next((a for a in request.get("actions", []) if "autopilot" not in a), None)
        if asker is None or action is None:
            return {"approved": False, "feedback": "The plan could not be approved here."}
        approved = await asker(
            "exit_plan_mode",
            {"summary": request.get("summary", ""), "plan": request.get("planContent", "")},
        )
        if not approved:
            return {"approved": False, "feedback": "The plan was not approved."}
        return {"approved": True, "selectedAction": action}

    return handle


async def apply_acp_mode(executor: Any, state: Any, session_id: str, config: Any) -> None:  # type: ignore[explicit-any]
    """Switch a Copilot ACP session to the turn's execution mode once, and verify it."""
    from omnigent.inner.acp_executor import _AGENT_METHOD_SET_CONFIG_OPTION

    mode = requested_mode(config)
    if mode is None or mode == state.execution_mode:
        return
    value = f"{ACP_MODE_PREFIX}{mode}"
    response = await executor._rpc(
        _AGENT_METHOD_SET_CONFIG_OPTION,
        {"sessionId": session_id, "configId": ACP_MODE_OPTION, "value": value},
    )
    if "error" in response:
        raise RuntimeError(response["error"].get("message", f"the {mode} mode was refused"))
    options = (response.get("result") or {}).get("configOptions")
    executor._note_config_options(options)
    confirmed = next(
        (
            option.get("currentValue")
            for option in options or []
            if isinstance(option, dict) and option.get("id") == ACP_MODE_OPTION
        ),
        None,
    )
    if confirmed != value:
        raise RuntimeError(f"Copilot did not confirm the {mode} execution mode.")
    state.execution_mode = mode
    logger.info("copilot acp session %s runs in %s execution mode", session_id, mode)


def check_permission_result(session: Any, requested: str, options: dict[str, Any]) -> None:  # type: ignore[explicit-any]
    """Log what the new SDK session runs with and refuse one that did not get *requested*."""
    result = getattr(session, "permission_mode_result", None)
    if result is not None and requested and (not result.success or result.mode.value != requested):
        reason = f", {result.reason}" if result.reason else ""
        raise RuntimeError(
            f"Copilot did not apply the {requested} permission mode "
            f"(it reported {result.mode.value}{reason})."
        )
    if result is None and requested:
        logger.warning("Copilot did not report whether the %s permission mode applied", requested)
    logger.info(
        "copilot sdk session permission mode=%s, working directory=%s, additional directories=%s",
        result.mode.value if result is not None else requested or "default",
        options.get("working_directory"),
        (options.get("filesystem") or {}).get("additional_directories") or [],
    )


def agent_profile_options(cwd: str) -> dict[str, list[str]]:
    """Point the SDK at the repository's custom agent profiles, which it does not discover alone.

    A profile that sets ``include-custom-instructions: true`` sees AGENTS.md; that and its
    tool list belong to the profile file, not to this session.
    """
    profiles = Path(cwd) / ".github" / "agents"
    return {"directories": [str(profiles)]} if profiles.is_dir() else {}
