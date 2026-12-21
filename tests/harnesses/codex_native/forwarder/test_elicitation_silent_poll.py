"""A Codex approval poll a proxy dropped silently is re-posted, and the forwarder's registry."""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from omnigent.harnesses.codex_native import forwarder as fwd

_EVENT: dict = {
    "id": 11,
    "method": "item/commandExecution/requestApproval",
    "params": {"threadId": "thread_a", "turn": {"id": "turn_a"}, "command": "ls"},
}


async def _no_backoff(_seconds: float) -> None:
    """Stand in for ``_elicitation_retry_sleep`` so the re-post is immediate."""


class _SilentThenAnsweringServer:
    """
    Loopback HTTP server: the first request is accepted and never answered (a proxy
    that dropped the poll), every later request is answered with the stored verdict.
    """

    def __init__(self) -> None:
        self.bodies: list[dict] = []
        self.port = 0
        self._server: asyncio.Server | None = None

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        head = await reader.readuntil(b"\r\n\r\n")
        length = next(
            int(line.split(b":", 1)[1])
            for line in head.split(b"\r\n")
            if line.lower().startswith(b"content-length")
        )
        self.bodies.append(json.loads(await reader.readexactly(length)))
        if len(self.bodies) == 1:
            await reader.read()  # held until the client gives up and closes
        else:
            payload = json.dumps({"decision": "accept"}).encode()
            writer.write(
                b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
                b"Connection: close\r\nContent-Length: %d\r\n\r\n%s" % (len(payload), payload)
            )
            await writer.drain()
        writer.close()

    async def __aenter__(self) -> _SilentThenAnsweringServer:
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        self.port = self._server.sockets[0].getsockname()[1]
        return self

    async def __aexit__(self, *_exc: object) -> None:
        assert self._server is not None
        self._server.close()
        await self._server.wait_closed()


@pytest.mark.asyncio
async def test_silently_dropped_poll_is_reposted_and_collects_the_stored_verdict(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The first poll never answers; the read cap ends it and the re-post gets the verdict."""
    monkeypatch.setattr(fwd, "HELD_POLL_READ_TIMEOUT_S", 0.3)
    monkeypatch.setattr(fwd, "_elicitation_retry_sleep", _no_backoff)
    async with _SilentThenAnsweringServer() as server:
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{server.port}") as client:
            result = await fwd._codex_elicitation_hook_result(client, "conv_x", event=_EVENT)

    assert result == {"decision": "accept"}
    # The same envelope re-parks the same elicitation id server-side.
    assert server.bodies == [_EVENT, _EVENT]


@pytest.mark.asyncio
async def test_forwarder_is_running_from_tracker_creation_until_it_closes() -> None:
    assert not fwd.forwarder_is_running("conv_reg")
    tracker = fwd._CodexElicitationTaskTracker("conv_reg")

    assert fwd.forwarder_is_running("conv_reg")
    assert not fwd.forwarder_is_running("conv_other")

    await tracker.close()

    assert not fwd.forwarder_is_running("conv_reg")


@pytest.mark.asyncio
async def test_closing_a_replaced_tracker_keeps_the_new_forwarder_registered() -> None:
    old = fwd._CodexElicitationTaskTracker("conv_swap")
    new = fwd._CodexElicitationTaskTracker("conv_swap")

    await old.close()

    assert fwd.forwarder_is_running("conv_swap")
    await new.close()
    assert not fwd.forwarder_is_running("conv_swap")


@pytest.mark.asyncio
async def test_antigravity_silently_dropped_poll_is_reposted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The Antigravity reader shares the Codex policy: the read cap ends a dropped poll."""
    from omnigent.harnesses.antigravity_native import reader
    from omnigent.server.schemas import ElicitationRequestParams

    monkeypatch.setattr(reader, "HELD_POLL_READ_TIMEOUT_S", 0.3)
    monkeypatch.setattr(reader, "_agy_elicitation_retry_sleep", _no_backoff)
    params = ElicitationRequestParams(mode="form", message="Run ls?")
    async with _SilentThenAnsweringServer() as server:
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{server.port}") as client:
            response = await reader._post_agy_elicitation_request(
                client, "conv_x", elicitation_id="elicit_agy_1", params=params
            )

    assert response is not None
    assert response.json() == {"decision": "accept"}
    assert [b["elicitation_id"] for b in server.bodies] == ["elicit_agy_1", "elicit_agy_1"]
