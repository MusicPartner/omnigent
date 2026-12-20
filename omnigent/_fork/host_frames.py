"""Harness reports, CLI updates and optional inventory families on the host tunnel."""

from __future__ import annotations

import functools
import logging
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


async def handle_version_request(
    host: HostProcess,
    socket: ClientConnection,
    frame: HostHarnessReportFrame | HostUpdateHarnessFrame,
) -> None:
    result: HostHarnessReportResultFrame | HostUpdateHarnessResultFrame
    if isinstance(frame, HostHarnessReportFrame):
        result = await host._run_host_subprocess_in_thread(lambda: _build_report(frame))
    else:
        result = await host._run_host_subprocess_in_thread(lambda: _update_harness(host, frame))
        if result.status in ("ok", "noop"):
            host._replace_capabilities(result.configured_harnesses, result.gateway_inference)
    await host._send_text(socket, host._encode_frame(result))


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


def resolve_version_result(
    connection: HostConnection, frame: HostHarnessReportResultFrame | HostUpdateHarnessResultFrame
) -> None:
    result: dict[str, Any] = {"status": frame.status}
    if isinstance(frame, HostHarnessReportResultFrame):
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
        HostMcpServersFrame,
        HostPluginsFrame,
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
        if isinstance(frame, (HostPluginsFrame, HostMcpServersFrame)):
            kind = (
                HostFrameKind.PLUGINS
                if isinstance(frame, HostPluginsFrame)
                else HostFrameKind.MCP_SERVERS
            )
            inventory_request: dict[str, object] = {
                "kind": kind.value,
                "request_id": frame.request_id,
            }
            if frame.families is not None:
                inventory_request["families"] = list(frame.families)
            return _encode_payload(inventory_request)
        return original(frame)

    return encode


def _decode(
    original: Callable[[frames.HostFrameKind, _JsonObject], frames.HostFrame], _module: ModuleType
) -> Callable[[frames.HostFrameKind, _JsonObject], frames.HostFrame]:
    from omnigent.host.frames import (
        HostFrameKind,
        HostMcpServersFrame,
        HostPluginsFrame,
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
            case HostFrameKind.MCP_SERVERS:
                return HostMcpServersFrame(
                    _required_str(msg, "request_id"), _inventory_families(msg)
                )
            case HostFrameKind.PLUGINS:
                return HostPluginsFrame(
                    request_id=_required_str(msg, "request_id"),
                    families=_inventory_families(msg),
                )
        return original(kind, msg)

    return decode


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


def _inventory_families(msg: _JsonObject) -> list[str] | None:
    raw = msg.get("families")
    if not isinstance(raw, list) or not all(isinstance(item, str) for item in raw):
        return None
    return list(raw)


register(
    Patch(
        "omnigent.host.frames",
        "encode_host_frame",
        _encode,
        "5c53f20a77b4bc61",
        "Harness reports, updates and opt-in inventory families.",
    )
)
register(
    Patch(
        "omnigent.host.frames",
        "_decode_known_host_frame",
        _decode,
        "e80836e8842b55f4",
        "Harness reports, updates and opt-in inventory families.",
    )
)
