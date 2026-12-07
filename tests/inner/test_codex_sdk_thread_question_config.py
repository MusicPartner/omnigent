"""Codex SDK threads enable the question tool so requestUserInput is reachable."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock

import pytest

from omnigent.inner.codex_executor import _CodexAppServerSession


class _FakeProcess:
    returncode = None


async def _thread_start_params(*, tools: list[dict], disable_native_tools: bool) -> dict:
    session = _CodexAppServerSession(
        codex_path="codex",
        cwd=".",
        env={},
        tool_executor=None,
        disable_native_tools=disable_native_tools,
    )
    session.start = AsyncMock()
    session._proc = _FakeProcess()
    session._request = AsyncMock(
        side_effect=[
            {"result": {"thread": {"id": "thread-1"}}},
            {"result": {"turn": {"id": "turn-1"}}},
        ]
    )

    async def complete() -> None:
        await asyncio.sleep(0.01)
        session._events.put_nowait(
            {"method": "turn/completed", "params": {"turn": {"id": "turn-1"}}}
        )

    task = asyncio.create_task(complete())
    _ = [
        event
        async for event in session.run_turn(
            messages=[{"role": "user", "content": "hi"}],
            tools=tools,
            system_prompt="",
            model="test-model",
            cwd=".",
            sandbox="workspace-write",
        )
    ]
    await task
    method, params = session._request.await_args_list[0].args[:2]
    assert method == "thread/start"
    return params


@pytest.mark.parametrize(
    ("tools", "disable_native_tools"),
    [
        ([], False),
        ([{"name": "sys_os_shell", "description": "Shell"}], False),
        ([], True),
    ],
)
def test_thread_start_enables_question_tool(tools: list[dict], disable_native_tools: bool) -> None:
    params = asyncio.run(
        _thread_start_params(tools=tools, disable_native_tools=disable_native_tools)
    )
    assert params["config"]["features.default_mode_request_user_input"] is True


def test_plain_thread_keeps_native_tools() -> None:
    params = asyncio.run(_thread_start_params(tools=[], disable_native_tools=False))
    assert params["config"] == {"features.default_mode_request_user_input": True}
