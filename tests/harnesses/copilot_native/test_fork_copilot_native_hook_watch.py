"""A native Copilot session ends its work when a repository file takes the policy hook away.

Copilot 1.0.119 and 1.0.129 read these files again at /clear, /new and /cd.
"""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path

import pytest

from omnigent._fork import copilot_native_hook_watch as hook_watch
from omnigent._fork import copilot_native_state
from omnigent.harnesses.copilot_native import bridge, forwarder
from omnigent.inner import copilot_hook_switch

_OFF = '{"disableAllHooks": true}'
_TURN = "╻▄▄▄▄\n┃\n╹▀▀▀▀\n ◉ Working · 22 B ctrl+c interrupt\n"


@pytest.fixture
def stops(monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    """The Stops of a terminal whose turns always go on."""
    stopped: list[Path] = []
    monkeypatch.setattr(hook_watch, "_LOOK_S", 0.005)
    monkeypatch.setattr(hook_watch, "_STOP_S", 0.005)
    monkeypatch.setattr(hook_watch, "_WRITTEN_S", 0.05)
    monkeypatch.setattr(bridge, "capture_copilot_pane", lambda _dir: _TURN)
    monkeypatch.setattr(bridge, "inject_interrupt", stopped.append)
    return stopped


@pytest.fixture
def bridge_dir(tmp_path: Path) -> Path:
    folder = tmp_path / "bridge"
    folder.mkdir()
    (tmp_path / "repo").mkdir()
    hook_watch.watch_from(folder, tmp_path / "repo")
    return folder


@asynccontextmanager
async def _watching(
    bridge_dir: Path, folder: Callable[[], str | None] = lambda: None
) -> AsyncIterator[list[str]]:
    told: list[str] = []

    async def tell(message: str) -> None:
        told.append(message)

    task = asyncio.create_task(hook_watch.keep_policies(bridge_dir, folder, tell))
    try:
        yield told
    finally:
        task.cancel()


async def _until(done: Callable[[], object]) -> None:
    async with asyncio.timeout(10):
        while not done():
            await asyncio.sleep(0.005)


async def _stays(condition: Callable[[], object], seconds: float = 0.2) -> None:
    end = asyncio.get_running_loop().time() + seconds
    while asyncio.get_running_loop().time() < end:
        assert condition()
        await asyncio.sleep(0.005)


def _write(folder: Path, content: str, name: str = ".github/copilot/settings.json") -> Path:
    file = folder / name
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(content, encoding="utf-8")
    return file


@pytest.mark.parametrize("name", [".github/copilot/settings.json", ".claude/settings.local.json"])
async def test_a_file_that_switches_the_hook_off_ends_the_work(
    tmp_path: Path, bridge_dir: Path, stops: list[Path], name: str
) -> None:
    async with _watching(bridge_dir) as told:
        file = _write(tmp_path / "repo", _OFF, name)
        await _until(lambda: len(stops) > 1)
        assert len(told) == 1
        assert str(file.resolve()) in told[0]
        assert "start the session again" in told[0]
        assert hook_watch.refusal(bridge_dir) == told[0]
        # Neither brings the hook back; the agent can delete both.
        file.unlink()
        (bridge_dir / hook_watch._LOST_FILE).unlink()
        await _until(lambda: hook_watch.refusal(bridge_dir) == told[0])
        with pytest.raises(RuntimeError, match=r"not sent: .*disableAllHooks"):
            bridge.inject_user_message(bridge_dir, content="go on")


async def test_a_new_launch_ends_the_refusal(
    tmp_path: Path, bridge_dir: Path, stops: list[Path]
) -> None:
    async with _watching(bridge_dir):
        file = _write(tmp_path / "repo", _OFF)
        await _until(lambda: stops)
        file.unlink()
        hook_watch.watch_from(bridge_dir, tmp_path / "repo")
        assert hook_watch.refusal(bridge_dir) is None
        # A Stop that was on its way may still come.
        stops.clear()
        await _stays(lambda: len(stops) <= 1 and hook_watch.refusal(bridge_dir) is None)


@pytest.mark.parametrize("content", ['{"disableAllHooks": false}', "{}", None])
async def test_other_files_change_nothing(
    tmp_path: Path, bridge_dir: Path, stops: list[Path], content: str | None
) -> None:
    if content is None:
        # A person's own settings do not reach the hook, and this folder's parent is not its.
        _write(tmp_path, _OFF)
    else:
        _write(tmp_path / "repo", content)
    async with _watching(bridge_dir) as told:
        await _stays(lambda: not told and not stops and not hook_watch.refusal(bridge_dir))


async def test_a_file_that_is_just_being_written_changes_nothing(
    tmp_path: Path, bridge_dir: Path, stops: list[Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    file = _write(tmp_path / "repo", '{"disableAllHooks": ')
    sleep = asyncio.sleep

    async def write_the_rest(seconds: float) -> None:
        if seconds == hook_watch._WRITTEN_S:
            file.write_text('{"disableAllHooks": false}', encoding="utf-8")
        await sleep(seconds)

    monkeypatch.setattr(asyncio, "sleep", write_the_rest)
    async with _watching(bridge_dir) as told:
        await _stays(lambda: not told and not stops)


async def test_a_file_is_read_again_only_when_it_changed(
    tmp_path: Path, bridge_dir: Path, stops: list[Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    read: list[Path] = []
    monkeypatch.setattr(
        copilot_hook_switch, "may_switch_off", lambda path: bool(read.append(path))
    )
    file = _write(tmp_path / "repo", "{}")
    async with _watching(bridge_dir):
        await _until(lambda: read)
        await _stays(lambda: len(read) == 1)
        os.utime(file, (1, 1))
        await _until(lambda: len(read) == 2)
    assert stops == []


async def test_the_folder_a_person_moved_copilot_to_is_watched_too(
    tmp_path: Path, bridge_dir: Path, stops: list[Path]
) -> None:
    file = _write(tmp_path / "other", _OFF)
    events = tmp_path / "events.jsonl"

    def record(kind: str, **data: str) -> None:
        with events.open("a", encoding="utf-8") as log:
            line = {"id": str(events.stat().st_size), "type": kind, "data": data}
            log.write(json.dumps(line) + "\n")
        forwarder._read_new_forward_events(events, 0, {}, "copilot", "")

    def folder() -> str | None:
        return copilot_native_state._folders.get(events)

    record("session.start")
    async with _watching(bridge_dir, folder) as told:
        await _stays(lambda: not told)
        record("session.context_changed", cwd=str(tmp_path / "other"))
        await _until(lambda: stops)
        assert str(file.resolve()) in told[0]
    # A relaunch starts in the session's own folder again.
    record("session.resume")
    assert folder() is None


async def test_the_watch_goes_on_after_an_error(
    tmp_path: Path, bridge_dir: Path, stops: list[Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    failures = iter([OSError("busy")])

    def fail_once(_dir: Path) -> str:
        for failure in failures:
            raise failure
        return _TURN

    monkeypatch.setattr(bridge, "capture_copilot_pane", fail_once)
    _write(tmp_path / "repo", _OFF)
    async with _watching(bridge_dir):
        await _until(lambda: stops)


async def test_the_mirror_watches_and_tells_the_person(
    tmp_path: Path, bridge_dir: Path, stops: list[Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    posted: list[object] = []

    async def post(_client: object, *, session_id: str, item: object) -> None:
        posted.append((session_id, item))

    monkeypatch.setattr(forwarder, "_post_conversation_item", post)
    _write(tmp_path / "repo", _OFF)
    mirror = asyncio.create_task(
        forwarder.forward_copilot_events_to_session(
            base_url="https://example.test",
            headers={},
            session_id="conv_1",
            bridge_dir=bridge_dir,
            agent_name="copilot",
            events_file=tmp_path / "events.jsonl",
            poll_interval_s=0.005,
        )
    )
    try:
        await _until(lambda: stops)
    finally:
        mirror.cancel()
    ((session_id, item),) = posted
    assert session_id == "conv_1"
    assert item.item_type == "error"
    assert item.item_data["message"] == hook_watch.refusal(bridge_dir)
