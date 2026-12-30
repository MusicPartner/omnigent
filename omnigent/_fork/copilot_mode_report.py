"""The mode that Copilot's SDK or ACP says it is in, from the harness process to the server.

An approved plan goes on in agent mode, which only Copilot's own report shows. Only the runner can
reach the server, so the harness process hands the mode over on a frame that the runner keeps.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncGenerator, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from omnigent._fork.copilot_modes import PERMISSION_MODES
from omnigent.inner.executor import ExecutorEvent
from omnigent.server.schemas import _SSEEventBase

if TYPE_CHECKING:
    import httpx

_logger = logging.getLogger(__name__)

MODE_FRAME = "harness.permission_mode"
_POST_TIMEOUT_S = 10.0
_AUTOPILOT = "+autopilot"
# What a session can be shown in. The page writes the last three as two words.
SHOWN_MODES = ("plan", *PERMISSION_MODES, *(f"{mode}{_AUTOPILOT}" for mode in PERMISSION_MODES))


def shown_mode(permission: str, execution: str) -> str:
    """One name for both modes, which never says less than what runs.

    A plan with Allow all still runs commands without asking, so it is shown as Allow all.
    """
    if execution == "autopilot":
        return f"{permission}{_AUTOPILOT}"
    return "plan" if execution == "plan" and permission != "allow-all" else permission


@dataclass
class ModeReport(ExecutorEvent):
    """The session is now in this mode."""

    mode: str = ""


class ModeFrame(_SSEEventBase):
    """Runner-only frame of a :class:`ModeReport`; never sent to clients."""

    type: Literal["harness.permission_mode"] = "harness.permission_mode"
    permission_mode: str


async def with_mode_reports(
    turn: AsyncGenerator[ExecutorEvent, None], now: Callable[[], str | None]
) -> AsyncGenerator[ExecutorEvent, None]:
    """Pass *turn* on, and report the mode before the next event whenever it is another one.

    Each turn reports it at least once, because the report before can have been lost.

    :param now: The mode by Copilot's last report, ``None`` for a session without modes.
    """
    reported = None
    try:
        async for event in turn:
            mode = now()
            if mode is not None and mode != reported:
                reported = mode
                yield ModeReport(mode=mode)
            yield event
    finally:
        await turn.aclose()


async def post_mode(client: httpx.AsyncClient, session_id: str, mode: object) -> None:
    """Tell the server the mode. Best effort: a failure is logged, never raised into the turn."""
    import httpx

    from omnigent.util.http_retry import wait_out_rate_limits

    body = {"type": "external_permission_mode_change", "data": {"permission_mode": mode}}
    try:
        response = await wait_out_rate_limits(
            lambda: client.post(
                f"/v1/sessions/{session_id}/events", json=body, timeout=_POST_TIMEOUT_S
            ),
            budget_s=_POST_TIMEOUT_S,
        )
        response.raise_for_status()
    except httpx.HTTPError as exc:
        _logger.warning("the mode of session %s was not stored: %s", session_id, exc)
