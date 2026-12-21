"""What a running Copilot backend supports and applied, discovered once per session."""

from __future__ import annotations

import functools
import json
import logging
from collections.abc import AsyncGenerator, Callable, Mapping
from dataclasses import dataclass
from typing import Any, Literal

import httpx

from omnigent._fork.copilot_modes import ACP_MODE_PREFIX, EXECUTION_MODES, SDK_TO_EXECUTION
from omnigent.inner.executor import ExecutorEvent
from omnigent.server.schemas import _SSEEventBase
from omnigent.util.http_retry import wait_out_rate_limits

logger = logging.getLogger(__name__)

# Informational for clients; nothing trusts it for access.
LABEL = "omnigent.copilot_capabilities"
PERMISSION_MODES = ("manual", "assisted", "allow-all")
_POST_TIMEOUT_S = 10.0
_posted: dict[str, str] = {}


@dataclass(frozen=True)
class Capabilities:
    backend: Literal["sdk", "acp"]
    permission: tuple[str, ...]
    execution: tuple[str, ...]
    subagents: bool
    fleet: bool
    applied_permission: str | None
    applied_execution: str | None

    def to_label(self) -> str:
        """Compact JSON that fits a session label (256 characters)."""
        return json.dumps(
            {
                "backend": self.backend,
                "permission": self.permission,
                "execution": self.execution,
                "subagents": self.subagents,
                "fleet": self.fleet,
                "applied": [self.applied_permission, self.applied_execution],
            },
            separators=(",", ":"),
        )


@dataclass
class CapabilitiesReported(ExecutorEvent):
    capabilities: Capabilities


class CapabilitiesFrame(_SSEEventBase):
    """Runner-only frame; the runner stores *label* on the session and never relays it."""

    type: Literal["copilot.capabilities"]
    label: str


async def sdk_capabilities(session: Any) -> Capabilities:  # type: ignore[explicit-any]
    """Read a new SDK session's support and applied modes; an old runtime gets the minimum."""
    permission = ["manual"]
    execution = ["agent"]
    applied_execution = None
    fleet = False
    try:
        offered = await session.rpc.permissions.get_capabilities()
        if offered.assisted_approval:
            permission.append("assisted")
        if offered.bypass_permissions:
            permission.append("allow-all")
        applied_execution = SDK_TO_EXECUTION[(await session.rpc.mode.get()).value]
        execution = list(EXECUTION_MODES)
        fleet = hasattr(session.rpc, "fleet")
    except Exception:
        logger.debug("copilot sdk could not report its capabilities", exc_info=True)
    result = getattr(session, "permission_mode_result", None)
    return Capabilities(
        backend="sdk",
        permission=tuple(permission),
        execution=tuple(execution),
        subagents=True,
        fleet=fleet,
        applied_permission=result.mode.value if result is not None else None,
        applied_execution=applied_execution,
    )


def _short_mode(value: object) -> str | None:
    if isinstance(value, str) and value.startswith(ACP_MODE_PREFIX):
        return value.removeprefix(ACP_MODE_PREFIX)
    return None


def acp_capabilities(
    mode_option: dict[str, Any] | None,  # type: ignore[explicit-any]
    applied_permission: str | None,
) -> Capabilities:
    """Read a new ACP session's support from the CLI's advertised ``mode`` option."""
    from omnigent.inner.acp_executor import _select_option_values

    option = mode_option or {}
    offered = [_short_mode(value) for value, _ in _select_option_values(option.get("options"))]
    return Capabilities(
        backend="acp",
        permission=PERMISSION_MODES,
        execution=tuple(mode for mode in EXECUTION_MODES if mode in offered),
        subagents=False,
        fleet=False,
        applied_permission=applied_permission,
        applied_execution=_short_mode(option.get("currentValue")),
    )


def wrap_acp_run_turn(
    original: Callable[..., AsyncGenerator[ExecutorEvent, None]],
) -> Callable[..., AsyncGenerator[ExecutorEvent, None]]:
    """Report an enrolled ACP session's capabilities once, ahead of its first event."""

    @functools.wraps(original)
    async def run_turn(
        self: Any, *args: Any, **kwargs: Any
    ) -> AsyncGenerator[ExecutorEvent, None]:  # type: ignore[explicit-any]
        state = getattr(self, "_copilot_effort", None)
        turn = original(self, *args, **kwargs)
        try:
            async for event in turn:
                applied = getattr(self, "_copilot_permission", None)
                if state is not None and not state.capabilities_reported and applied:
                    state.capabilities_reported = True
                    yield CapabilitiesReported(acp_capabilities(state.mode_option, applied))
                yield event
        finally:
            await turn.aclose()

    return run_turn


async def post_capabilities(client: httpx.AsyncClient, session_id: str, label: str) -> None:
    """Store *label* on the session. Best-effort: a failure never breaks the turn."""
    if _posted.get(session_id) == label:
        return
    try:
        response = await wait_out_rate_limits(
            lambda: client.patch(
                f"/v1/sessions/{session_id}",
                json={"labels": {LABEL: label}, "silent": True},
                params={"include_usage": "false"},
                timeout=_POST_TIMEOUT_S,
            )
        )
        response.raise_for_status()
    except httpx.HTTPError as exc:
        logger.warning("copilot capabilities post failed (session=%s): %s", session_id, exc)
        return
    _posted[session_id] = label


def offered_execution_modes(labels: Mapping[str, str]) -> tuple[str, ...] | None:
    """The execution modes a session reported, or ``None`` when it reported none."""
    try:
        record = json.loads(labels[LABEL])
        return tuple(str(mode) for mode in record["execution"])
    except (KeyError, ValueError, TypeError):
        return None


def describe(labels: Mapping[str, str]) -> list[str] | None:
    """Lines for a client to show: what the session offers and what it applied, or ``None``."""
    try:
        record = json.loads(labels[LABEL])
        permission, execution = record["applied"]
        offers = {kind: ", ".join(record[kind]) for kind in ("permission", "execution")}
        return [
            f"permission mode: {permission or 'unknown'} (offers {offers['permission']})",
            f"execution mode: {execution or 'unknown'} (offers {offers['execution']})",
        ]
    except (KeyError, ValueError, TypeError):
        return None
