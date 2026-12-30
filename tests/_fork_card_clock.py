"""How long a card that nobody answers stays open, measured with a clock that jumps.

Each function runs the form's own wait. Only the time is not real: it moves on to the next
timer as soon as nothing else is left to do.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import selectors
import threading
import time
from collections.abc import Awaitable, Callable
from concurrent.futures import Future
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from omnigent.runtime.harnesses._scaffold import HarnessApp, TurnContext

_SHELL = {"command": "echo hi"}


class _JumpingSelector(selectors.DefaultSelector):
    """Jumps over the time that the loop would sleep, except while a thread works."""

    def __init__(self) -> None:
        super().__init__()
        self.jumped = 0.0
        self.threads: set[asyncio.Future[Any]] = set()

    def select(self, timeout: float | None = None) -> Any:
        if self.threads or timeout is None:
            return super().select(0.01)
        events = super().select(0)
        if not events:
            self.jumped += timeout
        return events


class _JumpingLoop(asyncio.SelectorEventLoop):
    def __init__(self) -> None:
        self._jumping = _JumpingSelector()
        super().__init__(self._jumping)

    def time(self) -> float:
        return time.monotonic() + self._jumping.jumped

    def run_in_executor(self, executor: Any, func: Any, *args: Any) -> Any:
        future = super().run_in_executor(executor, func, *args)
        self._jumping.threads.add(future)
        future.add_done_callback(self._jumping.threads.discard)
        return future


def turn_seconds(work: Callable[[TurnContext], Awaitable[object]]) -> float:
    """After how long a turn that does *work* ends, with the real limits of a turn."""

    class App(HarnessApp):
        async def run_turn(self, _request: Any, ctx: TurnContext) -> None:
            await work(ctx)

    async def turn() -> float:
        loop, app = asyncio.get_running_loop(), App()
        ctx = TurnContext("resp_1", asyncio.Queue(), asyncio.Event())
        heartbeats = asyncio.create_task(app._heartbeat_loop(ctx))
        started = loop.time()
        with contextlib.suppress(RuntimeError, TimeoutError):
            await app._guarded_run_turn(None, ctx)  # type: ignore[arg-type]
        ended = loop.time()
        heartbeats.cancel()
        return ended - started

    with asyncio.Runner(loop_factory=_JumpingLoop) as runner:
        return runner.run(turn())


async def _nobody_answers(ctx: TurnContext) -> Any:
    """The worker's wait while the server shows the card of a policy."""
    return await ctx.evaluate_policy("ask", "PHASE_TOOL_CALL", {"name": "Bash"})


async def silent(ctx: TurnContext) -> None:
    from omnigent.server.schemas import OutputTextDeltaEvent

    ctx.emit(OutputTextDeltaEvent(type="response.output_text.delta", delta="hi"))
    await asyncio.Event().wait()


def claude_sdk(_monkeypatch: pytest.MonkeyPatch, _folder: Path) -> float:
    return turn_seconds(_nobody_answers)


def codex_sdk(_monkeypatch: pytest.MonkeyPatch, folder: Path) -> float:
    from omnigent.inner.codex_sdk_policy_hook import CodexPolicyGate

    async def decide(ctx: TurnContext) -> None:
        owner = SimpleNamespace(_policy_evaluator=lambda *_call: _nobody_answers(ctx))
        await CodexPolicyGate(owner).decide({"tool_name": "Bash", "tool_input": _SHELL})

    settings: Any = CodexPolicyGate(None).hooks_settings(folder)
    [hook] = settings["hooks"]["PreToolUse"][0]["hooks"]
    return min(hook["timeout"], turn_seconds(decide))


def copilot_sdk(_monkeypatch: pytest.MonkeyPatch, _folder: Path) -> float:
    from omnigent._fork.copilot_modes import guard_hook

    async def decide(ctx: TurnContext) -> None:
        executor: Any = SimpleNamespace(_elicitation_handler=None)
        call = {"toolName": "bash", "toolArgs": _SHELL}
        await guard_hook(executor, lambda *_call: _nobody_answers(ctx))(call, None)

    return turn_seconds(decide)


def copilot_acp(_monkeypatch: pytest.MonkeyPatch, folder: Path) -> float:
    from omnigent.inner.acp_assisted import AssistedGate
    from omnigent.inner.acp_copilot_policy_hook import _plugin_files
    from omnigent.inner.acp_executor import AcpAgentConfig, AcpExecutor

    async def decide(ctx: TurnContext) -> None:
        executor: Any = AcpExecutor(AcpAgentConfig(command="copilot --acp"), cwd=str(folder))
        executor._policy_evaluator = lambda *_call: _nobody_answers(ctx)
        await AssistedGate(executor).decide({"toolName": "bash", "toolArgs": _SHELL})

    [hook] = json.loads(_plugin_files(folder)["hooks.json"])["hooks"]["preToolUse"]
    return min(hook["timeoutSec"], turn_seconds(decide))


class _Clock:
    """Stands in for :mod:`time` in a hook that waits in a thread."""

    def __init__(self) -> None:
        self.now = 1000.0

    def monotonic(self) -> float:
        return self.now

    time = monotonic

    def sleep(self, seconds: float) -> None:
        self.now += seconds


def claude_terminal(monkeypatch: pytest.MonkeyPatch, folder: Path) -> float:
    """The server holds each request until the hook's own limit for one request ends it."""
    from omnigent.harnesses.claude_native import bridge, hook

    clock = _Clock()

    class Holds:
        def __init__(self, *, timeout: httpx.Timeout, **_options: object) -> None:
            self._read_s = timeout.read or 0.0

        def __enter__(self) -> Holds:
            return self

        def __exit__(self, *_exc: object) -> None:
            pass

        def post(self, _url: str, **_options: object) -> httpx.Response:
            clock.sleep(self._read_s)
            raise httpx.ReadTimeout("nobody answered")

    monkeypatch.setattr(bridge, "_BRIDGE_ROOT", folder.parent)
    monkeypatch.setattr(hook, "time", clock)
    monkeypatch.setattr(httpx, "Client", Holds)
    started = clock.now
    assert hook._post_hook_with_reattach("http://127.0.0.1:1/x", {}, {}, "claude") is None
    settings: Any = bridge.build_hook_settings(folder, ap_server_url="https://example.test")
    [entry] = settings["hooks"]["PermissionRequest"][0]["hooks"]
    return min(entry["timeout"], clock.now - started)


def codex_terminal(_monkeypatch: pytest.MonkeyPatch, folder: Path) -> float:
    """What the file of hooks tells Codex, which ends the hook itself."""
    from omnigent.harnesses.codex_native.app_server import _codex_policy_hooks_settings

    settings: Any = _codex_policy_hooks_settings(folder, "python")
    [entry] = settings["hooks"]["PreToolUse"][0]["hooks"]
    return entry["timeout"]


def copilot_terminal(monkeypatch: pytest.MonkeyPatch, folder: Path) -> float:
    from omnigent._fork import copilot_native_hooks as hooks
    from omnigent.native import native_policy_hook

    clock = _Clock()
    monkeypatch.setattr(native_policy_hook, "time", clock)
    monkeypatch.setattr(hooks, "time", clock)

    def minutes_pass(_futures: object, timeout: float) -> None:
        clock.sleep(max(timeout, 60.0))

    monkeypatch.setattr(hooks.concurrent.futures, "wait", minutes_pass)
    relay: Any = SimpleNamespace(_closed=threading.Event(), _bridge_dir=folder)
    started = clock.now
    with pytest.raises(hooks._EndedError, match="Nobody answered in time"):
        hooks._Wait(relay, lambda: False).until(Future())
    return clock.now - started
