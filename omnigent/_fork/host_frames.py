"""Harness reports, CLI updates and ACP agent changes on the host tunnel."""

from __future__ import annotations

import functools
import logging
import traceback
from collections.abc import Callable
from dataclasses import dataclass
from types import ModuleType
from typing import TYPE_CHECKING, Any

from omnigent._fork.patches import Patch, register
from omnigent.harness_accounts import HarnessAccounts
from omnigent.harness_availability import HarnessAvailability

if TYPE_CHECKING:
    from websockets.asyncio.client import ClientConnection

    from omnigent.host import frames
    from omnigent.host.connect import HostProcess
    from omnigent.server.host_registry import HostConnection
    from omnigent.util.json_types import JsonObject as _JsonObject

CAP_HARNESS_REPORT = "harness_report"
CAP_ACP_AGENTS = "acp_agents_config"
_logger = logging.getLogger("omnigent.host.connect")


@dataclass
class HostHarnessReportFrame:
    """Read installed versions locally; contact registries only on request."""

    request_id: str
    check_latest: bool = False


@dataclass
class HostHarnessReportResultFrame:
    """Return the per-harness version rows, or an error if the report failed."""

    request_id: str
    status: str
    harnesses: list[dict[str, Any]] | None = None
    error: str | None = None


@dataclass
class HostUpdateHarnessFrame:
    """Upgrade one harness CLI, refusing while sessions run unless forced."""

    request_id: str
    harness: str
    force: bool = False


@dataclass
class HostUpdateHarnessResultFrame:
    """Return the update outcome and refreshed harness snapshot."""

    request_id: str
    status: str
    version_before: str | None = None
    version_after: str | None = None
    running_sessions: int | None = None
    configured_harnesses: dict[str, HarnessAvailability] | None = None
    harness_accounts: HarnessAccounts | None = None
    gateway_inference: dict[str, bool] | None = None
    error: str | None = None


@dataclass
class HostAcpAgentsFrame:
    """List the host's ACP agents, or save or delete one in its config."""

    request_id: str
    action: str  # "list", "save" or "delete"
    agent: dict[str, object] | None = None


@dataclass
class HostAcpAgentsResultFrame:
    """Return the agents, with the new readiness after a change."""

    request_id: str
    status: str  # "ok", "refused" (the person can act on ``error``) or "failed"
    agents: list[dict[str, object]] | None = None
    configured_harnesses: dict[str, HarnessAvailability] | None = None
    error: str | None = None


REQUEST_FRAMES = (HostHarnessReportFrame, HostUpdateHarnessFrame, HostAcpAgentsFrame)
RESULT_FRAMES = (
    HostHarnessReportResultFrame,
    HostUpdateHarnessResultFrame,
    HostAcpAgentsResultFrame,
)


async def handle_request(
    host: HostProcess,
    socket: ClientConnection,
    frame: HostHarnessReportFrame | HostUpdateHarnessFrame | HostAcpAgentsFrame,
) -> None:
    result: HostHarnessReportResultFrame | HostUpdateHarnessResultFrame | HostAcpAgentsResultFrame
    if isinstance(frame, HostHarnessReportFrame):
        result = await host._run_host_subprocess_in_thread(lambda: _build_report(frame))
    elif isinstance(frame, HostAcpAgentsFrame):
        result = await host._run_host_subprocess_in_thread(lambda: _acp_agents(host, frame))
        if result.configured_harnesses is not None:
            host._replace_capabilities(result.configured_harnesses, None)
    else:
        result = await host._run_host_subprocess_in_thread(lambda: _update_harness(host, frame))
        if result.status in ("ok", "noop"):
            host._replace_capabilities(result.configured_harnesses, result.gateway_inference)
    await host._send_text(socket, host._encode_frame(result))


def _acp_agents(host: HostProcess, frame: HostAcpAgentsFrame) -> HostAcpAgentsResultFrame:
    from omnigent.onboarding import fork_acp_agents as writer

    agent = frame.agent or {}
    try:
        if frame.action == "list":
            return HostAcpAgentsResultFrame(frame.request_id, "ok", writer.listed_acp_agents())
        agent_id = agent.get("id")
        if frame.action == "delete":
            agents = writer.delete_acp_agent(str(agent_id))
        else:
            names = agent.get("env_passthrough")
            model = agent.get("model")
            agents = writer.save_acp_agent(
                None if agent_id is None else str(agent_id),
                writer.AcpAgentForm(
                    name=str(agent.get("name") or ""),
                    command=str(agent.get("command") or ""),
                    model=None if model is None else str(model),
                    env_passthrough=tuple(map(str, names)) if isinstance(names, list) else (),
                ),
            )
    except writer.AcpAgentRefused as exc:
        return HostAcpAgentsResultFrame(frame.request_id, "refused", error=str(exc))
    except Exception as exc:  # noqa: BLE001 - logged without its message
        # The frames without the message: an error about config.yaml can quote a key in it.
        where = "".join(traceback.format_tb(exc.__traceback__))
        _logger.error("Host ACP agent %s failed: %s\n%s", frame.action, type(exc).__name__, where)
        return HostAcpAgentsResultFrame(
            frame.request_id,
            "failed",
            error="The host could not change its ACP agents. See the host's log, then try again.",
        )
    configured, _ = host._fresh_harness_state()
    return HostAcpAgentsResultFrame(frame.request_id, "ok", agents, configured)


def _build_report(frame: HostHarnessReportFrame) -> HostHarnessReportResultFrame:
    from omnigent.onboarding.harness_report import build_harness_report

    try:
        rows = build_harness_report(check_latest=frame.check_latest)
    except Exception as exc:
        _logger.exception("Host harness report failed")
        return HostHarnessReportResultFrame(
            request_id=frame.request_id,
            status="failed",
            error=f"harness report failed: {type(exc).__name__}",
        )
    return HostHarnessReportResultFrame(
        request_id=frame.request_id, status="ok", harnesses=[row.as_dict() for row in rows]
    )


def _update_harness(
    host: HostProcess, frame: HostUpdateHarnessFrame
) -> HostUpdateHarnessResultFrame:
    from omnigent.gateway_inference import gateway_inference_map
    from omnigent.onboarding.harness_update import update_harness_cli

    outcome = update_harness_cli(
        frame.harness, force=frame.force, running_sessions=len(host._runners)
    )
    configured, accounts = host._fresh_harness_state()
    return HostUpdateHarnessResultFrame(
        request_id=frame.request_id,
        status=outcome.status,
        version_before=outcome.version_before,
        version_after=outcome.version_after,
        running_sessions=outcome.running_sessions,
        configured_harnesses=configured,
        harness_accounts=accounts,
        gateway_inference=gateway_inference_map(),
        error=outcome.error,
    )


def resolve_result(
    connection: HostConnection,
    frame: HostHarnessReportResultFrame | HostUpdateHarnessResultFrame | HostAcpAgentsResultFrame,
) -> None:
    result: dict[str, Any] = {"status": frame.status}
    if isinstance(frame, HostAcpAgentsResultFrame):
        # Request ids are random, so these share the reports' pending map.
        future = connection.pending_harness_reports.pop(frame.request_id, None)
        result.update(agents=frame.agents, configured_harnesses=frame.configured_harnesses)
    elif isinstance(frame, HostHarnessReportResultFrame):
        future = connection.pending_harness_reports.pop(frame.request_id, None)
        result["harnesses"] = frame.harnesses
    else:
        future = connection.pending_harness_updates.pop(frame.request_id, None)
        result.update(
            version_before=frame.version_before,
            version_after=frame.version_after,
            running_sessions=frame.running_sessions,
            configured_harnesses=frame.configured_harnesses,
            harness_accounts=frame.harness_accounts,
            gateway_inference=frame.gateway_inference,
        )
    if future is not None and not future.done():
        result["error"] = frame.error
        future.set_result(result)


def _encode(
    original: Callable[[frames.HostFrame], str], _module: ModuleType
) -> Callable[[frames.HostFrame], str]:
    from omnigent.host.frames import (
        HostFrameKind,
        _encode_configured_harnesses,
        _encode_payload,
    )

    @functools.wraps(original)
    def encode(frame: frames.HostFrame) -> str:
        if isinstance(frame, HostHarnessReportFrame):
            return _encode_payload(
                {
                    "kind": HostFrameKind.HARNESS_REPORT.value,
                    "request_id": frame.request_id,
                    "check_latest": frame.check_latest,
                }
            )
        if isinstance(frame, HostHarnessReportResultFrame):
            return _encode_payload(
                {
                    "kind": HostFrameKind.HARNESS_REPORT_RESULT.value,
                    "request_id": frame.request_id,
                    "status": frame.status,
                    "harnesses": frame.harnesses,
                    "error": frame.error,
                }
            )
        if isinstance(frame, HostUpdateHarnessFrame):
            return _encode_payload(
                {
                    "kind": HostFrameKind.UPDATE_HARNESS.value,
                    "request_id": frame.request_id,
                    "harness": frame.harness,
                    "force": frame.force,
                }
            )
        if isinstance(frame, HostUpdateHarnessResultFrame):
            return _encode_payload(
                {
                    "kind": HostFrameKind.UPDATE_HARNESS_RESULT.value,
                    "request_id": frame.request_id,
                    "status": frame.status,
                    "version_before": frame.version_before,
                    "version_after": frame.version_after,
                    "running_sessions": frame.running_sessions,
                    **_encode_configured_harnesses(frame.configured_harnesses),
                    "harness_accounts": frame.harness_accounts,
                    "gateway_inference": frame.gateway_inference,
                    "error": frame.error,
                }
            )
        if isinstance(frame, HostAcpAgentsFrame):
            return _encode_payload(
                {
                    "kind": HostFrameKind.ACP_AGENTS.value,
                    "request_id": frame.request_id,
                    "action": frame.action,
                    "agent": frame.agent,
                }
            )
        if isinstance(frame, HostAcpAgentsResultFrame):
            return _encode_payload(
                {
                    "kind": HostFrameKind.ACP_AGENTS_RESULT.value,
                    "request_id": frame.request_id,
                    "status": frame.status,
                    "agents": frame.agents,
                    **_encode_configured_harnesses(frame.configured_harnesses),
                    "error": frame.error,
                }
            )
        return original(frame)

    return encode


def _decode(
    original: Callable[[frames.HostFrameKind, _JsonObject], frames.HostFrame], _module: ModuleType
) -> Callable[[frames.HostFrameKind, _JsonObject], frames.HostFrame]:
    from omnigent.host.frames import (
        HostFrameKind,
        _required_str,
    )

    @functools.wraps(original)
    def decode(kind: frames.HostFrameKind, msg: _JsonObject) -> frames.HostFrame:
        match kind:
            case HostFrameKind.HARNESS_REPORT:
                return HostHarnessReportFrame(
                    request_id=_required_str(msg, "request_id"),
                    check_latest=bool(msg.get("check_latest", False)),
                )
            case HostFrameKind.HARNESS_REPORT_RESULT:
                return _decode_harness_report_result(msg)
            case HostFrameKind.UPDATE_HARNESS:
                return HostUpdateHarnessFrame(
                    request_id=_required_str(msg, "request_id"),
                    harness=_required_str(msg, "harness"),
                    force=bool(msg.get("force", False)),
                )
            case HostFrameKind.UPDATE_HARNESS_RESULT:
                return _decode_update_harness_result(msg)
            case HostFrameKind.ACP_AGENTS:
                agent = msg.get("agent")
                return HostAcpAgentsFrame(
                    request_id=_required_str(msg, "request_id"),
                    action=_required_str(msg, "action"),
                    agent=dict(agent) if isinstance(agent, dict) else None,
                )
            case HostFrameKind.ACP_AGENTS_RESULT:
                return _decode_acp_agents_result(msg)
        return original(kind, msg)

    return decode


def _decode_acp_agents_result(msg: _JsonObject) -> HostAcpAgentsResultFrame:
    """Decode a host.acp_agents_result frame."""
    from omnigent.host.frames import (
        _decode_configured_harnesses,
        _optional_nullable_str,
        _required_str,
    )

    agents = msg.get("agents")
    return HostAcpAgentsResultFrame(
        request_id=_required_str(msg, "request_id"),
        status=_required_str(msg, "status"),
        agents=(
            [dict(row) for row in agents if isinstance(row, dict)]
            if isinstance(agents, list)
            else None
        ),
        configured_harnesses=_decode_configured_harnesses(msg),
        error=_optional_nullable_str(msg, "error"),
    )


def _decode_harness_report_result(msg: _JsonObject) -> HostHarnessReportResultFrame:
    """Decode a host.harness_report_result frame."""
    from omnigent.host.frames import (
        _optional_nullable_str,
        _required_str,
    )

    harnesses = msg.get("harnesses")
    return HostHarnessReportResultFrame(
        request_id=_required_str(msg, "request_id"),
        status=_required_str(msg, "status"),
        harnesses=(
            [dict(row) for row in harnesses if isinstance(row, dict)]
            if isinstance(harnesses, list)
            else None
        ),
        error=_optional_nullable_str(msg, "error"),
    )


def _decode_update_harness_result(msg: _JsonObject) -> HostUpdateHarnessResultFrame:
    """Decode a host.update_harness_result frame."""
    from omnigent.harness_accounts import normalize_harness_accounts
    from omnigent.host.frames import (
        _decode_configured_harnesses,
        _optional_nullable_str,
        _required_str,
        optional_str_bool_map,
    )

    running = msg.get("running_sessions")
    return HostUpdateHarnessResultFrame(
        request_id=_required_str(msg, "request_id"),
        status=_required_str(msg, "status"),
        version_before=_optional_nullable_str(msg, "version_before"),
        version_after=_optional_nullable_str(msg, "version_after"),
        running_sessions=running if isinstance(running, int) else None,
        configured_harnesses=_decode_configured_harnesses(msg),
        harness_accounts=normalize_harness_accounts(msg.get("harness_accounts")),
        gateway_inference=optional_str_bool_map(msg, "gateway_inference"),
        error=_optional_nullable_str(msg, "error"),
    )


register(
    Patch(
        "omnigent.host.frames",
        "encode_host_frame",
        _encode,
        "3b6192a395b03aac",
        "Harness reports and updates.",
    )
)
register(
    Patch(
        "omnigent.host.frames",
        "_decode_known_host_frame",
        _decode,
        "932d75144c2e4865",
        "Harness reports and updates.",
    )
)
