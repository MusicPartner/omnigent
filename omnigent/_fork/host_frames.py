"""Harness reports, CLI updates and optional inventory families on the host tunnel."""

from __future__ import annotations

import functools
from collections.abc import Callable
from types import ModuleType
from typing import TYPE_CHECKING

from omnigent._fork.patches import Patch, register

if TYPE_CHECKING:
    from omnigent.host import frames
    from omnigent.util.json_types import JsonObject as _JsonObject


def _encode(
    original: Callable[[frames.HostFrame], str], _module: ModuleType
) -> Callable[[frames.HostFrame], str]:
    from omnigent.host.frames import (
        HostFrameKind,
        HostHarnessReportFrame,
        HostHarnessReportResultFrame,
        HostMcpServersFrame,
        HostPluginsFrame,
        HostUpdateHarnessFrame,
        HostUpdateHarnessResultFrame,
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
        HostHarnessReportFrame,
        HostMcpServersFrame,
        HostPluginsFrame,
        HostUpdateHarnessFrame,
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


def _decode_harness_report_result(msg: _JsonObject) -> frames.HostHarnessReportResultFrame:
    """Decode a host.harness_report_result frame."""
    from omnigent.host.frames import (
        HostHarnessReportResultFrame,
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


def _decode_update_harness_result(msg: _JsonObject) -> frames.HostUpdateHarnessResultFrame:
    """Decode a host.update_harness_result frame."""
    from omnigent.harness_accounts import normalize_harness_accounts
    from omnigent.host.frames import (
        HostUpdateHarnessResultFrame,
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
