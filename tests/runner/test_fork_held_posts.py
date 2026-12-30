"""Posts of a runner wait out the server's limit together, and none is lost."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable

import httpx
import pytest

from omnigent._fork import held_posts
from omnigent.runner import acp_model_options
from omnigent.util import http_retry

_LIMITED = httpx.Response(429, headers={"Retry-After": "60"})
_TAKEN = httpx.Response(200, request=httpx.Request("POST", "http://server.invalid"))


class _Server:
    """Answers in turn, and notes when each post came by a clock that only waiting moves."""

    def __init__(self, *answers: httpx.Response) -> None:
        self.now = 0.0
        self.answers = list(answers)
        self.posts: list[tuple[str, float]] = []

    async def sleep(self, seconds: float) -> None:
        await asyncio.sleep(0)
        self.now += seconds

    def post(self, name: str) -> Callable[[], object]:
        async def send() -> httpx.Response:
            self.posts.append((name, self.now))
            await asyncio.sleep(0)
            return self.answers.pop(0) if self.answers else _TAKEN

        return send


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch) -> _Server:
    server = _Server()
    monkeypatch.setattr(http_retry, "_clock", lambda: server.now)
    monkeypatch.setattr(held_posts, "_sleep", server.sleep)
    monkeypatch.setattr(held_posts, "_gate", http_retry.RateLimitGate())
    return server


async def test_one_limited_post_holds_back_the_others(
    server: _Server, caplog: pytest.LogCaptureFixture
) -> None:
    server.answers = [_LIMITED, _LIMITED]
    with caplog.at_level(logging.WARNING, held_posts.__name__):
        first = asyncio.create_task(held_posts.post_held(server.post("first")))
        while not held_posts.held_s():
            await asyncio.sleep(0)
        assert await held_posts.post_held(server.post("second")) is _TAKEN
        assert await first is _TAKEN
    assert server.posts[0] == ("first", 0.0)
    assert min(at for _, at in server.posts[1:]) >= 60
    assert [name for name, _ in server.posts].count("second") <= 2
    # One for each wait, however many posts it holds back.
    assert len(caplog.records) == 2


async def test_another_answer_is_the_callers(server: _Server) -> None:
    refused = httpx.Response(503)
    server.answers = [refused]
    assert await held_posts.post_held(server.post("a")) is refused
    assert server.posts == [("a", 0.0)]


async def test_a_turn_does_not_wait_for_a_held_post_and_the_newest_is_stored(
    server: _Server, monkeypatch: pytest.MonkeyPatch
) -> None:
    over = asyncio.Event()

    async def until_over(seconds: float) -> None:
        await over.wait()
        await server.sleep(seconds)

    monkeypatch.setattr(held_posts, "_sleep", until_over)
    server.answers = [_LIMITED]
    for name, kind in (("old list", "list"), ("title", "title"), ("new list", "list")):
        await held_posts.post_latest("conv_1", kind, server.post(name), budget_s=0.01)
    waiting = list(held_posts._waiting.values())
    over.set()
    await asyncio.gather(*waiting)
    assert [name for name, _ in server.posts] == ["old list", "title", "new list"]
    assert server.posts[1][1] >= 60
    assert held_posts._waiting == {}


async def test_a_failure_does_not_reach_the_turn(
    server: _Server, caplog: pytest.LogCaptureFixture
) -> None:
    server.answers = [httpx.Response(500, request=_TAKEN.request)]
    with caplog.at_level(logging.WARNING, held_posts.__name__):
        await held_posts.post_latest("conv_1", "title", server.post("title"), budget_s=5)
    assert [record.getMessage().split(":")[0] for record in caplog.records] == [
        "title of session conv_1 was not stored"
    ]


async def test_the_model_list_of_an_acp_agent_goes_again_after_the_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    acp_model_options.forget_delivered()
    posted: list[object] = []
    waits: list[float] = []

    def respond(request: httpx.Request) -> httpx.Response:
        posted.append(json.loads(request.content)["data"]["models"])
        return _LIMITED if len(posted) == 1 else httpx.Response(200, json={})

    async def sleep(seconds: float) -> None:
        waits.append(seconds)

    monkeypatch.setattr(http_retry, "_sleep", sleep)
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(respond), base_url="http://server.invalid"
    ) as client:
        for _ in range(2):
            await acp_model_options.post_acp_model_options(
                client, session_id="conv_1", models=[{"id": "m"}]
            )
    # The second turn has nothing to send: the server has the list.
    assert posted == [[{"id": "m"}]] * 2
    assert len(waits) == 1 and waits[0] >= 60
