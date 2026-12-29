"""The hooks of Codex (SDK) and Copilot (ACP) wait for a person on one local connection.

Windows drops a connection that one side has closed after two minutes, whoever still waits on it.
So a hook must not close its side to mark the end of its request. The tests look for that with a
short wait, on a real socket and with the hook as the CLI runs it.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from omnigent.inner import acp_assisted_hook
from omnigent.inner.acp_assisted import AssistedGate
from omnigent.inner.acp_copilot_policy_hook import GATE_PORT_ENV
from omnigent.inner.codex_sdk_policy_hook import CodexPolicyGate, ask_gate

_PAYLOAD = {"toolName": "powershell", "toolArgs": {"command": "echo 'Grüße & 日本語'"}}
_WORKER: Any = SimpleNamespace(sandboxed=False, allow_network=True, close=lambda: None)
_WAIT_S = 0.3
_GATES = pytest.mark.parametrize("gate_type", [CodexPolicyGate, AssistedGate])


def _slow(gate_type: type[CodexPolicyGate], wait_s: float) -> Any:
    """A gate whose person answers after *wait_s*, and that notes a side closed meanwhile."""

    class _Slow(gate_type):  # type: ignore[misc, valid-type]
        closed: bool | None = None

        async def _serve(
            self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, begun: bytes = b""
        ) -> None:
            self.reader = reader
            await super()._serve(reader, writer, begun)

        async def decide(self, payload: object) -> dict[str, object] | None:
            try:
                await asyncio.wait_for(self.reader.read(1), wait_s)
                self.closed = True
            except TimeoutError:
                self.closed = False
            return {"late": payload}

    return _Slow(object())


async def _ask_through_the_hook(gate: Any, folder: Path) -> object:
    """Return what the hook of the harness that *gate* serves gives its CLI."""
    if not isinstance(gate, AssistedGate):
        gate.register(folder, _WORKER)
        return await asyncio.to_thread(ask_gate, folder, _PAYLOAD)
    env = {**os.environ, GATE_PORT_ENV: str(gate.port), "OMNIGENT_ACP_GATE_TOKEN": gate._token}
    hook = await asyncio.create_subprocess_exec(
        *(sys.executable, "-I", "-X", "utf8", str(acp_assisted_hook.__file__)),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        env=env,
    )
    said, _ = await hook.communicate(json.dumps(_PAYLOAD).encode())
    return json.loads(said)


async def _late_answer(gate_type: type[CodexPolicyGate], folder: Path, wait_s: float) -> None:
    gate = _slow(gate_type, wait_s)
    await gate.start()
    try:
        assert await _ask_through_the_hook(gate, folder) == {"late": _PAYLOAD}
    finally:
        gate.close()
    assert gate.closed is False


@_GATES
async def test_a_late_answer_reaches_the_hook_which_keeps_its_side_open(
    gate_type: type[CodexPolicyGate], tmp_path: Path
) -> None:
    await _late_answer(gate_type, tmp_path, _WAIT_S)


async def _send(gate: Any, request: bytes, *, close: bool = False) -> bytes:
    reader, writer = await asyncio.open_connection("127.0.0.1", gate.port)
    try:
        writer.write(request)
        if close:
            writer.write_eof()
        return await asyncio.wait_for(reader.read(), 10)
    finally:
        writer.close()


@_GATES
async def test_the_length_ends_a_request_and_nothing_else_is_answered(
    gate_type: type[CodexPolicyGate],
) -> None:
    gate = _slow(gate_type, 0.01)
    await gate.start()
    try:
        body = json.dumps({"token": gate._token, "payload": _PAYLOAD}).encode()
        framed = b"%d\n%b" % (len(body), body)
        assert json.loads(await _send(gate, framed)) == {"output": {"late": _PAYLOAD}}
        for broken in (body, b"-1\n" + body, b"x\n" + body, framed[:-1], b""):
            assert await _send(gate, broken, close=True) == b""
        forged = json.dumps({"token": "forged", "payload": _PAYLOAD}).encode()
        assert await _send(gate, b"%d\n%b" % (len(forged), forged)) == b""
    finally:
        gate.close()
