"""The mode that Copilot's SDK or ACP reports, from the harness process to the server."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncGenerator, Callable
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from omnigent._fork import copilot_modes, patches
from omnigent._fork.copilot_mode_report import (
    MODE_FRAME,
    SHOWN_MODES,
    ModeReport,
    post_mode,
    shown_mode,
    with_mode_reports,
)
from omnigent._fork.copilot_modes import EXECUTION, LABEL, MODE
from omnigent._fork.copilot_session_report import post_harness_frame
from omnigent.inner.executor import ExecutorEvent, TextChunk, TurnComplete

patches.install()


@pytest.mark.parametrize(
    ("permission", "execution", "shown"),
    [
        ("manual", "agent", "manual"),
        ("assisted", "interactive", "assisted"),
        ("assisted", "plan", "plan"),
        ("allow-all", "plan", "allow-all"),
        ("assisted", "autopilot", "assisted+autopilot"),
        ("allow-all", "autopilot", "allow-all+autopilot"),
    ],
)
def test_the_shown_mode_never_says_less_than_what_runs(
    permission: str, execution: str, shown: str
) -> None:
    assert shown_mode(permission, execution) == shown
    assert shown in SHOWN_MODES


def _mode_changed(mode: str, agent_id: str | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        type="SessionEventType.SESSION_MODE_CHANGED", data={"newMode": mode}, agent_id=agent_id
    )


async def test_the_sdk_reports_that_an_approved_plan_goes_on_in_agent_mode() -> None:
    listeners: list[Callable[[Any], None]] = []
    executor: Any = SimpleNamespace(
        _sdk=SimpleNamespace(permission_mode="assisted", execution=None)
    )
    assert copilot_modes._shown_mode(executor) is None  # a session without modes
    copilot_modes._follow_execution(executor, SimpleNamespace(on=listeners.append), "plan")

    async def turn() -> AsyncGenerator[ExecutorEvent, None]:
        yield TextChunk(text="the plan")
        listeners[0](_mode_changed("autopilot", agent_id="a-sub-agent"))
        listeners[0](_mode_changed("unheard-of"))
        yield TextChunk(text="approve?")
        listeners[0](_mode_changed("interactive"))
        yield TurnComplete(response="done")

    def now() -> str | None:
        return copilot_modes._shown_mode(executor)

    events = [event async for event in with_mode_reports(turn(), now)]
    assert [getattr(event, "mode", type(event).__name__) for event in events] == [
        "plan",
        "TextChunk",
        "TextChunk",
        "assisted",
        "TurnComplete",
    ]


async def test_the_next_turn_reports_the_mode_again_as_the_report_can_be_lost() -> None:
    async def turn() -> AsyncGenerator[ExecutorEvent, None]:
        yield TextChunk(text="one")
        yield TurnComplete(response="one")

    for _ in range(2):
        events = [event async for event in with_mode_reports(turn(), lambda: "plan")]
        assert [event.mode for event in events if isinstance(event, ModeReport)] == ["plan"]


def test_the_harness_process_hands_a_report_to_the_runner() -> None:
    from omnigent.runtime.harnesses._executor_adapter import ExecutorAdapter

    emitted: list[Any] = []
    adapter = ExecutorAdapter(executor_factory=lambda: SimpleNamespace())  # type: ignore[arg-type]
    adapter._translate_event(
        ModeReport(mode="assisted"),
        SimpleNamespace(emit=emitted.append),  # type: ignore[arg-type]
    )
    [frame] = [event.model_dump(exclude_none=True) for event in emitted]
    assert (frame["type"], frame["permission_mode"]) == (MODE_FRAME, "assisted")


async def test_a_plan_that_was_left_is_reported_where_the_shown_mode_stays() -> None:
    """A plan with Allow all is shown as Allow all, so its name does not tell."""
    left = False

    async def turn() -> AsyncGenerator[ExecutorEvent, None]:
        nonlocal left
        yield TextChunk(text="the plan")
        left = True
        yield TurnComplete(response="done")

    reports = with_mode_reports(turn(), lambda: "allow-all", lambda: left)
    assert [event.plan_left async for event in reports if isinstance(event, ModeReport)] == [
        False,
        True,
    ]


@pytest.mark.parametrize("stored", ["plan", "autopilot"])
async def test_the_runner_starts_the_next_client_behind_the_approved_plan(stored: str) -> None:
    from omnigent.runtime import launch_contributions

    chosen = {LABEL: "copilot", MODE: "assisted", EXECUTION: stored}
    posted: list[Any] = []

    def answer(request: httpx.Request) -> httpx.Response:
        posted.append(json.loads(request.content)["data"])
        return httpx.Response(202)

    launch_contributions.note_session_labels("conv_left", chosen)
    tasks: list[asyncio.Task[object]] = []
    try:
        transport = httpx.MockTransport(answer)
        async with httpx.AsyncClient(transport=transport, base_url="http://server") as client:
            for left in (False, True):
                frame = {"type": MODE_FRAME, "permission_mode": "assisted", "plan_left": left}
                assert post_harness_frame(client, "conv_left", frame, {}, tasks)
                state = launch_contributions.session_launch_state("conv_left")
                assert state is not None
                goes_on = "agent" if left and stored == "plan" else stored
                assert state.labels == chosen | {EXECUTION: goes_on}
            await asyncio.gather(*tasks)
    finally:
        launch_contributions.forget_session("conv_left")
    assert {"permission_mode": "assisted", "plan_left": True} in posted


async def test_a_new_mode_takes_back_a_report_that_still_waits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A plan that is chosen again would end by the report about the plan before."""
    from starlette.responses import Response

    from omnigent._fork import held_posts
    from omnigent._fork.copilot_running_mode import restart_in_mode

    posted: list[httpx.Request] = []

    async def limited(_seconds: float) -> None:
        await asyncio.Event().wait()

    async def release(_session_id: str) -> Response:
        return Response(status_code=200)

    monkeypatch.setattr(held_posts, "held_s", lambda: 60.0)
    monkeypatch.setattr(held_posts, "_sleep", limited)
    transport = httpx.MockTransport(lambda request: posted.append(request) or httpx.Response(202))
    async with httpx.AsyncClient(transport=transport, base_url="http://server.example") as client:
        report = asyncio.create_task(post_mode(client, "conv_again", "assisted", True))
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert ("conv_again", "mode") in held_posts._waiting
        chosen = {LABEL: "copilot", MODE: "assisted", EXECUTION: "plan"}
        answer = await restart_in_mode("conv_again", "copilot", chosen, release)
        await asyncio.wait_for(report, 5)
    assert answer.status_code == 200
    assert (posted, held_posts._waiting) == ([], {})


@pytest.mark.parametrize("status", [202, 400])
async def test_the_runner_posts_the_mode_and_survives_a_refusal(status: int) -> None:
    posted: list[tuple[str, bytes]] = []

    def answer(request: httpx.Request) -> httpx.Response:
        posted.append((request.url.path, request.content))
        return httpx.Response(status)

    transport = httpx.MockTransport(answer)
    async with httpx.AsyncClient(transport=transport, base_url="http://server.example") as client:
        await post_mode(client, "conv_1", "plan")
    [(path, body)] = posted
    assert path == "/v1/sessions/conv_1/events"
    assert b"external_permission_mode_change" in body and b'"plan"' in body
