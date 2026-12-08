"""Fork tests for WSTunnelTransport: cancellation on close and per-request ownership."""

from __future__ import annotations

import asyncio

import pytest

from omnigent.runner.transports.ws_tunnel.frames import (
    HelloFrame,
    RequestCancelFrame,
    decode_frame,
)
from omnigent.runner.transports.ws_tunnel.registry import TunnelRegistry
from omnigent.runner.transports.ws_tunnel.transport import (
    WSTunnelTransport,
    _TunneledByteStream,
)


class _NoopWS:
    async def send_text(self, data: str) -> None:
        pass

    async def receive_text(self) -> str:
        return await asyncio.Future()


def _hello() -> HelloFrame:
    return HelloFrame(runner_version="0.1.0", frame_protocol_version=1, harnesses=[], envs=[])


@pytest.mark.asyncio
async def test_tunneled_byte_stream_aclose_queues_one_cancel_frame() -> None:
    """aclose() asks the runner to cancel the request, once, and closes it in the registry."""
    reg = TunnelRegistry()
    session = reg.register("r1", _NoopWS(), _hello())
    state = reg.open_request("r1", "req1")

    stream = _TunneledByteStream(reg, "r1", "req1", state)
    await stream.aclose()

    frame = decode_frame(session.outbound_queue.get_nowait().data)
    assert isinstance(frame, RequestCancelFrame)
    assert frame.id == "req1"
    assert frame.reason == "client_disconnected"
    assert "req1" not in session.in_flight

    await stream.aclose()
    assert session.outbound_queue.empty()


@pytest.mark.asyncio
async def test_transport_aclose_leaves_the_session_and_its_requests_alone() -> None:
    """Closing the shared transport must not tear down the session or its in-flight requests."""
    reg = TunnelRegistry()
    session = reg.register("r1", _NoopWS(), _hello())
    state = reg.open_request("r1", "req1")

    await WSTunnelTransport(reg, "r1").aclose()

    assert reg.get("r1") is session
    assert session.in_flight["req1"] is state
