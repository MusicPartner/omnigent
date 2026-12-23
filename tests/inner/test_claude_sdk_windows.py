"""Windows hooks of the Claude SDK executor module."""

from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from omnigent.inner import claude_sdk_executor as sdk


@pytest.mark.parametrize("platform", ["win32", "linux"])
def test_find_system_claude_prefers_native_only_on_win32(
    monkeypatch: pytest.MonkeyPatch, platform: str
) -> None:
    monkeypatch.setattr(sdk, "sys", SimpleNamespace(platform=platform))
    monkeypatch.setattr(sdk, "resolve_cli_binary", Mock(return_value="claude.cmd"))
    prefer = Mock(return_value="claude.exe")
    monkeypatch.setattr(sdk, "prefer_native_claude_exe", prefer)
    assert sdk._find_system_claude() == ("claude.exe" if platform == "win32" else "claude.cmd")


@pytest.mark.parametrize(
    ("windows", "omnigent_stops_it", "levels"),
    [
        (True, True, [logging.DEBUG]),
        (True, False, [logging.ERROR]),
        (False, True, [logging.ERROR]),
    ],
    ids=["stopped-by-omnigent", "died-on-its-own", "posix-unchanged"],
)
def test_only_an_end_nobody_asked_for_is_an_error(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    windows: bool,
    omnigent_stops_it: bool,
    levels: list[int],
) -> None:
    """The SDK's own reader sees the CLI end with code 15 in every row."""
    query_module = pytest.importorskip("claude_agent_sdk._internal.query")
    from claude_agent_sdk import ProcessError

    class _Transport:
        _stdout_stream = _stdin_stream = _stderr_stream = None

        def __init__(self) -> None:
            self.exited = asyncio.Event()
            self._process = SimpleNamespace(
                returncode=None, wait=self.exited.wait, exit=self.exited.set
            )

        async def read_messages(self):
            await self.exited.wait()
            raise ProcessError("Command failed with exit code 15", exit_code=15)
            yield {}

    async def scenario() -> list[object]:
        transport = _Transport()
        query = query_module.Query(transport, is_streaming_mode=True)
        await query.start()
        await asyncio.sleep(0)
        client = SimpleNamespace(_query=query, _transport=transport)
        if not omnigent_stops_it:
            transport.exited.set()
            await query._read_task.wait()
            transport._process.returncode = 15
        await sdk.ClaudeSDKExecutor._force_close_client(client)
        await query._read_task.wait()
        sent = []
        while (message := query._message_receive.receive_nowait())["type"] != "end":
            sent.append(message["type"])
        return sent

    monkeypatch.setattr(sdk, "IS_WINDOWS", windows)
    monkeypatch.setattr(sdk, "_terminate_process_tree", lambda process: process.exit())
    caplog.set_level(logging.DEBUG)

    sent = asyncio.run(scenario())

    records = [r for r in caplog.records if "exit code 15" in r.getMessage()]
    assert [r.levelno for r in records] == levels
    # A caller that is still waiting for the turn learns of the end either way.
    assert sent == ["error"]
