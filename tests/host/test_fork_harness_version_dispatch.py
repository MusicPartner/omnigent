from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

from omnigent.harness_install_spec import HarnessInstallSpec
from omnigent.host.connect import HostProcess
from omnigent.host.frames import (
    HostHarnessReportFrame,
    HostHarnessReportResultFrame,
    HostUpdateHarnessFrame,
    HostUpdateHarnessResultFrame,
    decode_host_frame,
)
from omnigent.host.identity import HostIdentity
from omnigent.onboarding import harness_report, harness_update


@pytest.mark.parametrize(
    ("frame", "status", "error"),
    [
        (HostHarnessReportFrame("report"), "ok", None),
        (
            HostHarnessReportFrame("report", check_latest=True),
            "failed",
            "harness report failed: OSError",
        ),
        (HostUpdateHarnessFrame("update", "example"), "busy", None),
        (HostUpdateHarnessFrame("update", "example", force=True), "noop", None),
    ],
)
async def test_version_dispatch_replies_and_refreshes_only_after_successful_update(
    frame: HostHarnessReportFrame | HostUpdateHarnessFrame,
    status: str,
    error: str | None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def install_specs() -> dict[str, HarnessInstallSpec]:
        if error is not None:
            raise OSError(error)
        return {}

    monkeypatch.setattr(harness_report, "_all_harness_install", install_specs)
    monkeypatch.setattr(harness_report, "harness_version_sources", dict)
    monkeypatch.setattr(harness_update, "updatable_install_key", lambda harness: harness)
    monkeypatch.setattr(harness_update, "harness_cli_version_probe", lambda _key: (True, "1.0"))
    monkeypatch.setattr(
        harness_update, "harness_install_spec", lambda key: HarnessInstallSpec(key, key, None)
    )
    host = HostProcess(
        HostIdentity(host_id="example-host", name="example-host"),
        "https://server.example.test",
        interactive_shells=["bash"],
    )
    monkeypatch.setattr(host, "_runners", {"active": object()})
    monkeypatch.setattr(host, "_fresh_harness_state", lambda: ({"example": True}, {}))
    send = AsyncMock()
    monkeypatch.setattr(host, "_send_text", send)
    socket = object()

    await host._dispatch_host_frame(socket, frame)

    send.assert_awaited_once()
    assert send.await_args.args[0] is socket
    result = decode_host_frame(send.await_args.args[1])
    if isinstance(frame, HostHarnessReportFrame):
        assert isinstance(result, HostHarnessReportResultFrame)
        assert result.harnesses == ([] if status == "ok" else None)
    else:
        assert isinstance(result, HostUpdateHarnessResultFrame)
        assert result.running_sessions == (1 if status == "busy" else None)
    assert (result.request_id, result.status, result.error) == (frame.request_id, status, error)
    assert host._configured_harnesses == ({"example": True} if status == "noop" else None)
