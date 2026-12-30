"""The chat of a native Copilot session follows /clear and /new typed into the terminal."""

from __future__ import annotations

import asyncio
import functools
import json
import os
import time
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from omnigent._fork import copilot_import, held_posts
from omnigent._fork import copilot_native_clear as clear
from omnigent._fork import copilot_native_hook_watch as hook_watch
from omnigent._fork import copilot_native_status as status
from omnigent.harnesses.copilot_native import bridge, forwarder
from omnigent.util.http_retry import RateLimitGate
from tests._helpers.polling import poll_until_async

_RESTS = f"╻{'▄' * 40}\n┃\n╹{'▀' * 40}\n Interactive · / commands   gpt-4.1\n"
_BUSY = httpx.Response(400, json={"error": {"message": "Stop the current turn"}})
_SUB_AGENT = httpx.Response(400, json={"error": {"message": "/clear is only for a chat"}})
_RECORDING = "5b0f7c1e-3a52-4c55-9a0e-0d6a2f1b7c11"
_DONE = httpx.Response(202, json={"session_id": "conv_new"})


class _Follower:
    """The follower of one session, and what it sends and says."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("OMNIGENT_DATA_DIR", str(tmp_path / "data"))
        monkeypatch.setattr(bridge, "_BRIDGE_ROOT", tmp_path / "bridges")
        self.answers: list[httpx.Response | Exception] = [_DONE]
        self.sent: list[tuple[str, dict[str, object]]] = []
        self.told: list[str] = []
        self.screen = _RESTS
        self.own, self.new = tmp_path / "own", tmp_path / "new"
        self.session = status._Session(log=(self.own / "events.jsonl", tmp_path / "bridge"))
        self.watch = hook_watch._Watch([], set(), began=1_500_000_000)
        self.writes_in(self.own)
        monkeypatch.setitem(hook_watch._watches, tmp_path / "bridge", self.watch)
        monkeypatch.setattr(clear, "_LOOK_S", 0.005)
        monkeypatch.setattr(clear, "_RETRY_S", 0.005)
        monkeypatch.setattr(bridge, "capture_copilot_pane", lambda _dir: self.screen)
        monkeypatch.setattr(
            "omnigent.cli_auth.open_server_client",
            lambda base_url, **_: httpx.AsyncClient(
                base_url=base_url, transport=httpx.MockTransport(self._answer)
            ),
        )

    def _answer(self, request: httpx.Request) -> httpx.Response:
        self.sent.append((request.url.path, json.loads(request.content)))
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, Exception):
            raise answer
        return answer

    def writes_in(self, folder: Path) -> None:
        folder.mkdir(exist_ok=True)
        lock = folder / "inuse.42.lock"
        lock.touch()
        self.watch.locks[lock.name] = lock

    async def _tell(self, text: str) -> None:
        self.told.append(text)

    def follow(self) -> asyncio.Task[None]:
        connection = {"base_url": "http://server", "headers": {}, "session_id": "conv_old"}
        return asyncio.create_task(
            clear.continue_elsewhere(forwarder, connection, self.session, self._tell)
        )


@pytest.fixture
def follower(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Follower:
    return _Follower(tmp_path, monkeypatch)


async def test_the_chat_moves_once_copilot_rests_in_another_recording(
    follower: _Follower,
) -> None:
    task = follower.follow()
    waits = {
        "its own recording": lambda: None,
        "a turn that runs": lambda: (follower.session.begin(), follower.writes_in(follower.new)),
    }
    for change in waits.values():
        change()
        await asyncio.sleep(0.1)  # custom-lint: disable=sleep-then-assert -- absence is checked
        assert follower.sent == []
    follower.session.over = follower.session.began + 1
    await asyncio.wait_for(task, 5)
    assert follower.sent == [("/v1/sessions/conv_old/events", {"type": "clear", "data": {}})]
    assert follower.told == []


async def test_what_a_person_types_while_the_chat_moves_is_not_lost(
    follower: _Follower, monkeypatch: pytest.MonkeyPatch
) -> None:
    follower.writes_in(follower.new)
    monkeypatch.setitem(status._sessions, "conv_old", follower.session)
    answers: list[int] = []
    typed = iter([_RESTS.replace("┃\n", "┃ and the te\n"), _RESTS])

    async def server(_request: httpx.Request) -> httpx.Response:
        follower.screen = next(typed)  # since the runner looked
        release = await clear.release_terminal("conv_old")
        answers.append(release.status_code)
        follower.screen = _RESTS
        return _DONE if release.status_code == 200 else _BUSY

    monkeypatch.setattr(
        "omnigent.cli_auth.open_server_client",
        lambda base_url, **_: httpx.AsyncClient(
            base_url=base_url, transport=httpx.MockTransport(server)
        ),
    )
    await asyncio.wait_for(follower.follow(), 5)
    assert (answers, follower.told, follower.session.leaving) == ([409, 200], [], False)


async def test_a_refusal_that_passes_is_not_told(follower: _Follower) -> None:
    follower.answers = [_BUSY, httpx.ConnectError("gone"), httpx.Response(503), _DONE]
    follower.writes_in(follower.new)
    await asyncio.wait_for(follower.follow(), 5)
    assert (len(follower.sent), follower.told) == (4, [])


async def test_a_server_that_takes_no_more_requests_has_not_refused(
    follower: _Follower, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(held_posts, "_gate", RateLimitGate(base_s=0.001, max_s=0.001))
    limited = [httpx.Response(429)] * clear._REFUSALS
    follower.answers = [*limited, httpx.Response(429, headers={"Retry-After": "1"}), _DONE]
    follower.writes_in(follower.new)
    began = time.monotonic()
    await asyncio.wait_for(follower.follow(), 10)
    assert (len(follower.sent), follower.told) == (len(limited) + 2, [])
    assert time.monotonic() - began >= 1


async def test_a_person_reads_why_a_chat_stays_behind_and_the_next_clear_is_tried(
    follower: _Follower, tmp_path: Path
) -> None:
    follower.answers = [_SUB_AGENT]
    follower.writes_in(follower.new)
    task = follower.follow()
    await poll_until_async(lambda: bool(follower.told), interval_s=0.005)
    await asyncio.sleep(0.1)  # custom-lint: disable=sleep-then-assert -- absence is checked
    assert len(follower.sent) == clear._REFUSALS
    assert len(follower.told) == 1 and follower.told[0].endswith("/clear is only for a chat")

    follower.answers = [_DONE]
    follower.writes_in(tmp_path / "newer")
    await asyncio.wait_for(task, 5)
    assert (len(follower.sent), len(follower.told)) == (clear._REFUSALS + 1, 1)


@pytest.mark.parametrize("claimed", [True, False], ids=["continued", "made-for-a-chat"])
async def test_a_conversation_of_another_chat_is_not_taken_from_it(
    follower: _Follower, tmp_path: Path, claimed: bool
) -> None:
    own_of_another = bridge.copilot_session_id_for_conversation("conv_other")
    taken = tmp_path / (_RECORDING if claimed else own_of_another)
    assert copilot_import.release_recording(taken.name, "conv_before") is claimed
    assert copilot_import.claim_recording("conv_other", taken.name, "conv_before") is claimed
    follower.writes_in(taken)
    task = follower.follow()
    await poll_until_async(lambda: bool(follower.told), interval_s=0.005)
    await asyncio.sleep(0.1)  # custom-lint: disable=sleep-then-assert -- absence is checked
    assert (follower.sent, len(follower.told)) == ([], 1)
    assert "belongs to another chat" in follower.told[0]

    follower.writes_in(follower.new)
    await asyncio.wait_for(task, 5)
    assert len(follower.sent) == 1


@pytest.mark.parametrize(
    "screen",
    [
        _RESTS.replace("┃\n", "┃ and then\n"),
        "Keyboard shortcuts\n\n esc close",  # a page such as /help covers the input line
        _RESTS.replace("╻▄", "??"),  # an input line in an unknown form
    ],
)
async def test_the_chat_waits_for_text_that_a_person_types(
    follower: _Follower, screen: str
) -> None:
    follower.screen = screen
    follower.writes_in(follower.new)
    task = follower.follow()
    await asyncio.sleep(0.1)  # custom-lint: disable=sleep-then-assert -- absence is checked
    assert follower.sent == []
    follower.screen = _RESTS
    await asyncio.wait_for(task, 5)


def _look(follower: _Follower, *newest_first: Path) -> Path | None:
    """What the runner finds, with the recordings changed in this order."""
    for age, folder in enumerate(newest_first):
        os.utime(folder, (2_000_000_000 - age, 2_000_000_000 - age))
    hook_watch._look(follower.watch, follower.own)
    return follower.session.elsewhere()


def _left_behind(folder: Path, name: str) -> None:
    folder.mkdir(exist_ok=True)
    (folder / name).touch()
    os.utime(folder / name, (1_000_000_000, 1_000_000_000))


def test_the_lock_of_an_ended_copilot_does_not_hold_the_chat_back(follower: _Follower) -> None:
    """After a resume the recording can still have the lock of the Copilot before it."""
    follower.watch.locks.clear()
    _left_behind(follower.own, "inuse.7.lock")
    (follower.own / "inuse.42.lock").touch()
    assert _look(follower, follower.own) is None
    # /new: the lock is in both recordings from then on.
    follower.new.mkdir()
    (follower.new / "inuse.42.lock").touch()
    assert _look(follower, follower.new, follower.own) == follower.new


def test_a_reopened_chat_does_not_follow_the_chat_that_left_it(follower: _Follower) -> None:
    """/new left one lock name in both recordings, and the new chat is the active one."""
    follower.watch.locks.clear()
    for folder in (follower.own, follower.new):
        _left_behind(folder, "inuse.7.lock")
    (follower.new / "inuse.50.lock").touch()
    assert _look(follower, follower.new, follower.own) is None  # its Copilot is only starting
    (follower.own / "inuse.42.lock").touch()
    assert _look(follower, follower.new, follower.own) is None


def test_new_is_seen_before_its_first_message(follower: _Follower) -> None:
    """Copilot writes in the folder it leaves after it made the new one, which has no log yet."""
    follower.watch.locks.clear()
    follower.new.mkdir()
    for folder, at in ((follower.own, 1_600_000_000), (follower.new, 1_600_000_009)):
        (folder / "inuse.42.lock").touch()
        os.utime(folder / "inuse.42.lock", (at, at))
    log = follower.own / "events.jsonl"
    log.touch()
    os.utime(log, (1_600_000_005, 1_600_000_005))
    assert _look(follower, follower.own, follower.new) == follower.new
    # /resume back to it, and a message: the lock is as old as before, and the log goes on.
    os.utime(log, (1_600_000_020, 1_600_000_020))
    assert _look(follower, follower.new, follower.own) is None


async def test_the_new_session_shows_what_copilot_wrote_before_it_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A recording that was there at a launch is otherwise taken as posted."""
    monkeypatch.setenv("OMNIGENT_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(bridge, "_BRIDGE_ROOT", tmp_path / "bridges")
    bridge_dir = bridge.bridge_dir_for_session_id("conv_new")
    assert copilot_import.release_recording(_RECORDING, "conv_old")
    assert copilot_import.claim_recording("conv_new", _RECORDING, "conv_old")
    events_file = tmp_path / "events.jsonl"
    record = {"id": "r1", "type": "user.message", "data": {"content": "go on"}}
    events_file.write_text(json.dumps(record) + "\n", encoding="utf-8")
    posted: list[str] = []

    async def post(_client: object, *, item: SimpleNamespace, **_: object) -> None:
        posted.append(item.item_data["content"][0]["text"])

    monkeypatch.setattr(forwarder, "_post_conversation_item", post)

    def shows(texts: list[str]) -> bool:
        seen = forwarder._read_state(bridge_dir).seen_uuids or []
        return posted == texts and len(seen) == len(texts) + 1

    # The runner can end before the first launch shows anything, and starts the terminal again.
    forwarder.clear_copilot_bridge_state(bridge_dir)
    for texts in (["go on"], ["go on", "and on"]):
        mirror = asyncio.create_task(
            forwarder.forward_copilot_events_to_session(
                base_url="http://server",
                headers={},
                session_id="conv_new",
                bridge_dir=bridge_dir,
                agent_name="copilot",
                events_file=events_file,
                poll_interval_s=0.005,
            )
        )
        try:
            await poll_until_async(functools.partial(shows, texts), timeout_s=5, interval_s=0.005)
        finally:
            mirror.cancel()
        assert copilot_import.claim_recording("conv_new", _RECORDING, "conv_old")
        forwarder.clear_copilot_bridge_state(bridge_dir)
        record = {"id": "r2", "type": "user.message", "data": {"content": "and on"}}
        with events_file.open("a", encoding="utf-8") as recording:
            recording.write(json.dumps(record) + "\n")
