"""A native Copilot terminal ends when a repository file takes the policy hook away.

Copilot 1.0.119 and 1.0.129 read these files again at /clear, /new and /cd.
"""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from omnigent._fork import copilot_native_approvals, copilot_native_state
from omnigent._fork import copilot_native_hook_watch as hook_watch
from omnigent._fork.copilot_native_hooks import CopilotHooks
from omnigent.harnesses.copilot_native import bridge, forwarder
from omnigent.inner import copilot_hook_switch

_OFF = '{"disableAllHooks": true}'
_CONFLICT = '{\n<<<<<<< HEAD\n"disableAllHooks": true,\n=======\n>>>>>>> other\n}'


@dataclass
class _Terminal:
    ended: int = 0
    running: bool = True
    failures: list[Exception] = field(default_factory=list)

    async def end(self) -> None:
        if self.failures:
            raise self.failures.pop()
        self.ended += 1
        self.running = False


@pytest.fixture
def bridge_dir(tmp_path: Path) -> Path:
    folder = tmp_path / "bridge"
    folder.mkdir()
    (tmp_path / "repo").mkdir()
    return folder


@pytest.fixture
def terminal(tmp_path: Path, bridge_dir: Path, monkeypatch: pytest.MonkeyPatch) -> _Terminal:
    """The terminal of a session in ``repo``."""
    monkeypatch.setattr(hook_watch, "_LOOK_S", 0.005)
    monkeypatch.setattr(hook_watch, "_RETRY_S", 0.005)
    monkeypatch.setenv("COPILOT_HOME", str(tmp_path / "home"))
    terminal = _Terminal()
    hook_watch.set_terminal(bridge_dir, running=lambda: terminal.running, end=terminal.end)
    hook_watch.watch_from(bridge_dir, tmp_path / "repo")
    return terminal


@asynccontextmanager
async def _watching(bridge_dir: Path) -> AsyncIterator[list[str]]:
    told: list[str] = []

    async def tell(message: str) -> None:
        told.append(message)

    recording = _recording(bridge_dir.parent, "first")
    task = asyncio.create_task(hook_watch.keep_policies(bridge_dir, recording, tell))
    try:
        yield told
    finally:
        task.cancel()


def _recording(root: Path, name: str) -> Path:
    folder = root / "session-state" / name
    folder.mkdir(parents=True, exist_ok=True)
    return folder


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
async def test_a_file_that_switches_the_hook_off_ends_the_terminal(
    tmp_path: Path, bridge_dir: Path, terminal: _Terminal, name: str
) -> None:
    async with _watching(bridge_dir) as told:
        file = _write(tmp_path / "repo", _OFF, name)
        await _until(lambda: told)
        assert terminal.ended == 1
        assert str(file.resolve()) in told[0]
        assert "send your message again: it starts GitHub Copilot again" in told[0]
        with pytest.raises(RuntimeError, match=r"not sent: .*disableAllHooks"):
            bridge.inject_user_message(bridge_dir, content="go on")
        await _stays(lambda: (terminal.ended, len(told)) == (1, 1))


@pytest.mark.parametrize("content", [_OFF, '{"disabledHooks": ["3f2a"]}'])
async def test_the_persons_settings_end_the_terminal_too(
    tmp_path: Path,
    bridge_dir: Path,
    terminal: _Terminal,
    content: str,
) -> None:
    async with _watching(bridge_dir) as told:
        await _stays(lambda: not told, 0.05)
        file = _write(tmp_path / "home", content, "settings.json")
        await _until(lambda: told)
        assert terminal.ended == 1 and str(file) in told[0]


async def test_a_changed_plugin_ends_the_terminal_and_the_next_message_starts_it(
    tmp_path: Path, bridge_dir: Path, terminal: _Terminal, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Emptied while Copilot rests, it would be loaded at /clear, and no call came here again."""
    plugin = bridge_dir / "plugin" / "hooks.json"
    hooks = CopilotHooks(*(SimpleNamespace(),) * 3, "s1")  # type: ignore[arg-type]
    monkeypatch.setattr(bridge, "_BRIDGE_ROOT", tmp_path)
    hooks.write_plugin({plugin: b"ours"})
    monkeypatch.setattr(copilot_native_approvals, "hooks_of", lambda _: hooks)
    async with _watching(bridge_dir) as told:
        await _stays(lambda: not told, 0.05)
        plugin.write_bytes(b"{}")
        await _until(lambda: told)
    assert terminal.ended == 1 and plugin.read_bytes() == b"ours"
    assert hook_watch.refusal(bridge_dir) is None


async def test_a_new_launch_ends_the_refusal(
    tmp_path: Path, bridge_dir: Path, terminal: _Terminal
) -> None:
    async with _watching(bridge_dir) as told:
        file = _write(tmp_path / "repo", _OFF)
        await _until(lambda: told)
    file.unlink()
    terminal.running = True
    hook_watch.watch_from(bridge_dir, tmp_path / "repo")
    async with _watching(bridge_dir):
        await _stays(lambda: terminal.ended == 1 and hook_watch.refusal(bridge_dir) is None)


@pytest.mark.parametrize("content", ['{"disableAllHooks": false}', "{}", _CONFLICT, None])
async def test_other_files_change_nothing(
    tmp_path: Path, bridge_dir: Path, terminal: _Terminal, content: str | None
) -> None:
    if content is None:
        # A person's own settings do not reach the hook, and this folder's parent is not its.
        _write(tmp_path, _OFF)
    else:
        _write(tmp_path / "repo", content)
    async with _watching(bridge_dir) as told:
        await _stays(
            lambda: not told and not terminal.ended and not hook_watch.refusal(bridge_dir)
        )


def test_a_damaged_file_ends_the_terminal_when_it_names_the_switch_and_stays(
    tmp_path: Path, bridge_dir: Path, terminal: _Terminal, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = 0.0
    monkeypatch.setattr(hook_watch, "time", SimpleNamespace(monotonic=lambda: now))
    repo = tmp_path / "repo"
    watch = hook_watch._watches[bridge_dir]
    recording = _recording(tmp_path, "first")
    # A conflict about something else can stay as long as it wants.
    file = _write(repo, _CONFLICT.replace("disableAllHooks", "model"))
    for _ in range(2):
        assert hook_watch._look(watch, recording) is None
        now += hook_watch._DAMAGED_S + 1
    file.write_text(_CONFLICT, encoding="utf-8")
    assert hook_watch._look(watch, recording) is None
    now += hook_watch._DAMAGED_S - 1
    assert hook_watch._look(watch, recording) is None
    # A repair in between starts the time again, as does a file that was away.
    file.write_text("{}", encoding="utf-8")
    assert hook_watch._look(watch, recording) is None
    file.write_text(_CONFLICT, encoding="utf-8")
    now += 2
    assert hook_watch._look(watch, recording) is None
    file.unlink()
    assert hook_watch._look(watch, recording) is None
    file.write_text(_CONFLICT, encoding="utf-8")
    now += hook_watch._DAMAGED_S + 1
    assert hook_watch._look(watch, recording) is None
    now += hook_watch._DAMAGED_S + 1
    assert hook_watch._look(watch, recording) == file.resolve()


def test_a_folder_without_access_does_not_hide_the_other_files(
    tmp_path: Path, bridge_dir: Path, terminal: _Terminal, monkeypatch: pytest.MonkeyPatch
) -> None:
    watch = hook_watch._watches[bridge_dir]
    denied, stat = watch.files[0], Path.stat

    def stat_unless_denied(path: Path, **options: bool) -> os.stat_result:
        if path == denied:
            raise PermissionError(path)
        return stat(path, **options)

    monkeypatch.setattr(Path, "stat", stat_unless_denied)
    recording = _recording(tmp_path, "first")
    assert hook_watch._look(watch, recording) is None
    watch.files[-1].parent.mkdir(parents=True, exist_ok=True)
    watch.files[-1].write_text(_OFF, encoding="utf-8")
    assert hook_watch._look(watch, recording) == watch.files[-1]


async def test_a_file_is_read_again_only_when_it_changed(
    tmp_path: Path, bridge_dir: Path, terminal: _Terminal, monkeypatch: pytest.MonkeyPatch
) -> None:
    read: list[Path] = []
    monkeypatch.setattr(copilot_hook_switch, "switches_off", lambda path: bool(read.append(path)))
    file = _write(tmp_path / "repo", "{}")
    async with _watching(bridge_dir):
        await _until(lambda: read)
        await _stays(lambda: len(read) == 1)
        os.utime(file, (1, 1))
        await _until(lambda: len(read) == 2)
    assert not terminal.ended


async def test_a_folder_a_person_moved_copilot_to_is_watched_in_every_recording(
    tmp_path: Path, bridge_dir: Path, terminal: _Terminal
) -> None:
    first, second = _recording(tmp_path, "first"), _recording(tmp_path, "second")

    def write(recording: Path, folder: str) -> None:
        text = f"id: x\ncwd: {json.dumps(str(tmp_path / folder))}\n"
        (recording / "workspace.yaml").write_text(text, encoding="utf-8")

    write(first, "repo")
    (first / "inuse.42.lock").touch()
    # The recording of another session, which works in such a repository.
    foreign = _recording(tmp_path, "foreign")
    write(foreign, "foreign-repo")
    (foreign / "inuse.7.lock").touch()
    _write(tmp_path / "foreign-repo", _OFF)
    file = _write(tmp_path / "other", _OFF)
    async with _watching(bridge_dir) as told:
        await _stays(lambda: not told)
        # /clear, then /cd.
        write(second, "repo")
        (first / "inuse.42.lock").unlink()
        (second / "inuse.42.lock").touch()
        await _stays(lambda: not told)
        write(second, "other")
        await _until(lambda: told)
    assert str(file.resolve()) in told[0]
    assert terminal.ended == 1


async def test_after_new_the_newest_recording_with_the_lock_counts(
    tmp_path: Path, bridge_dir: Path, terminal: _Terminal
) -> None:
    """/new keeps the recording before it open, so both hold a lock of the same name."""
    first, second = _recording(tmp_path, "first"), _recording(tmp_path, "second")
    for recording, folder in ((first, "repo"), (second, "other")):
        text = f"id: x\ncwd: {json.dumps(str(tmp_path / folder))}\n"
        (recording / "workspace.yaml").write_text(text, encoding="utf-8")
    watch = hook_watch._watches[bridge_dir]

    def looks_at(*, newest: Path) -> Path:
        for age, recording in enumerate((newest, second if newest == first else first)):
            os.utime(recording, (2_000_000_000 - age, 2_000_000_000 - age))
        assert hook_watch._look(watch, first) is None
        return watch.locks["inuse.42.lock"].parent

    (first / "inuse.42.lock").touch()
    assert looks_at(newest=first) == first
    # The recording of another process that is newer changes nothing.
    (second / "inuse.7.lock").touch()
    assert looks_at(newest=second) == first
    (second / "inuse.42.lock").touch()
    assert looks_at(newest=second) == second
    # /resume goes back to the first one, whose lock stayed. The next message shows it.
    log = first / "events.jsonl"
    log.touch()
    after = (second / "inuse.42.lock").stat().st_mtime + 1
    os.utime(log, (after, after))
    assert looks_at(newest=first) == first
    # Its new folder is watched from then on, whichever of them is written.
    file = _write(tmp_path / "other", _OFF)
    assert hook_watch._look(watch, first) == file.resolve()


async def test_the_watch_goes_on_after_an_error(
    tmp_path: Path, bridge_dir: Path, terminal: _Terminal
) -> None:
    terminal.failures.append(OSError("busy"))
    _write(tmp_path / "repo", _OFF)
    async with _watching(bridge_dir) as told:
        await _until(lambda: told)
    assert terminal.ended == 1


async def test_the_watch_ends_with_the_terminal(
    tmp_path: Path, bridge_dir: Path, terminal: _Terminal
) -> None:
    terminal.running = False
    _write(tmp_path / "repo", _OFF)
    async with asyncio.timeout(10), _watching(bridge_dir) as told:
        await hook_watch.keep_policies(bridge_dir, _recording(tmp_path, "first"), told.append)
    assert not told
    assert not terminal.ended


@pytest.mark.parametrize("turn", ["", "copilot:1"], ids=["idle", "turn-open"])
async def test_the_mirror_tells_the_person_and_fails_the_open_turn(
    tmp_path: Path,
    bridge_dir: Path,
    terminal: _Terminal,
    monkeypatch: pytest.MonkeyPatch,
    turn: str,
) -> None:
    items, statuses = [], []

    async def post_item(_client: object, *, session_id: str, item: object) -> None:
        items.append((session_id, item))

    async def post_status(_client: object, *, session_id: str, terminal: object) -> None:
        statuses.append((session_id, terminal))

    monkeypatch.setattr(forwarder, "_post_conversation_item", post_item)
    monkeypatch.setattr(forwarder, "_post_external_session_status", post_status)
    monkeypatch.setattr(copilot_native_state, "_MIRROR_CATCHES_UP_S", 0.05)
    events = _recording(tmp_path, "first") / "events.jsonl"
    records = [{"id": "0", "type": "session.start", "data": {}}]
    if turn:
        records.append({"id": "1", "type": "assistant.turn_start", "data": {}})
    events.write_text("".join(json.dumps(record) + "\n" for record in records), encoding="utf-8")
    forwarder._write_state(bridge_dir, forwarder._ForwardState())
    _write(tmp_path / "repo", _OFF)
    mirror = asyncio.create_task(
        forwarder.forward_copilot_events_to_session(
            base_url="https://example.test",
            headers={},
            session_id="conv_1",
            bridge_dir=bridge_dir,
            agent_name="copilot",
            events_file=events,
            poll_interval_s=0.005,
        )
    )
    try:
        await _until(lambda: items and [status for _, status in statuses][-1:] != [None])
        await _until(lambda: not turn or statuses[-1][1].status == "failed")
    finally:
        mirror.cancel()
    ((session_id, item),) = items
    assert session_id == "conv_1"
    assert item.item_type == "error"
    message = item.item_data["message"]
    assert message == f"GitHub Copilot was ended in this session. {hook_watch.refusal(bridge_dir)}"
    if turn:
        # The web shows one card for both only when they have all of this in common.
        failed = statuses[-1][1]
        assert (failed.response_id, failed.output) == (item.response_id, message)
        assert (item.response_id, item.item_data["code"]) == (turn, "native_turn_error")
    else:
        assert statuses == []


# An hour ahead: parametrized records are built before the launch they follow.
def _record(kind: str, *, after_s: float = 3600.0, **more: object) -> str:
    stamp = (datetime.now(UTC) + timedelta(seconds=after_s)).isoformat()
    return json.dumps({"type": kind, "data": {}, "id": kind, "timestamp": stamp, **more}) + "\n"


@pytest.fixture
def hooks(monkeypatch: pytest.MonkeyPatch) -> CopilotHooks:
    """What answers the hooks of a launch of which Copilot has called none yet."""
    hooks = CopilotHooks(*(SimpleNamespace(),) * 3, "s1")  # type: ignore[arg-type]
    monkeypatch.setattr(copilot_native_approvals, "hooks_of", lambda _: hooks)
    return hooks


async def test_a_turn_that_no_hook_saw_ends_the_terminal(
    tmp_path: Path, bridge_dir: Path, terminal: _Terminal, hooks: CopilotHooks
) -> None:
    """The organization lets only its own hooks run, so no call would reach the policies."""
    log = _recording(bridge_dir.parent, "first") / "events.jsonl"
    async with _watching(bridge_dir) as told:
        log.write_text(_record("user.message") + _record("assistant.turn_start"), "utf-8")
        await _until(lambda: told)
        assert terminal.ended == 1
        assert copilot_hook_switch.HOOK_NOT_RUN in told[0]
        assert "allowManagedHooksOnly" in told[0] and "administrator" in told[0]
        with pytest.raises(RuntimeError, match=r"not sent: .*allowManagedHooksOnly"):
            bridge.inject_user_message(bridge_dir, content="go on")
        await _stays(lambda: (terminal.ended, len(told)) == (1, 1))


async def test_a_turn_after_a_hook_changes_nothing(
    bridge_dir: Path, terminal: _Terminal, hooks: CopilotHooks
) -> None:
    log = _recording(bridge_dir.parent, "first") / "events.jsonl"
    hooks.ran = True
    async with _watching(bridge_dir) as told:
        # Copilot calls the prompt hook for a turn that /every starts too.
        message = _record("user.message", data={"source": "schedule-3"})
        log.write_text(message + _record("assistant.turn_start"), "utf-8")
        await _stays(lambda: not told and terminal.running)


@pytest.mark.parametrize(
    "records",
    [
        # However long Copilot takes to start, without a turn nothing can be told.
        [],
        [_record("session.start"), _record("user.message")],
        # A resumed recording holds the turns of earlier launches.
        [_record("assistant.turn_start", after_s=-3600)],
        # A sub-agent works only after a turn of the main agent.
        [_record("assistant.turn_start", agentId="a1")],
        [_record("assistant.turn_start").rstrip()],
    ],
)
async def test_without_a_new_turn_the_hook_is_not_missed(
    bridge_dir: Path, terminal: _Terminal, hooks: CopilotHooks, records: list[str]
) -> None:
    log = _recording(bridge_dir.parent, "first") / "events.jsonl"
    log.write_text("".join(records), "utf-8")
    async with _watching(bridge_dir) as told:
        await _stays(lambda: not told and terminal.running)


@pytest.mark.parametrize("stamp", [None, "soon", 5])
async def test_a_turn_without_a_time_counts_when_it_comes_after_the_first_look(
    bridge_dir: Path, terminal: _Terminal, hooks: CopilotHooks, stamp: object
) -> None:
    """Such a record must not end the watch either, which would let the next turn go on."""
    log = _recording(bridge_dir.parent, "first") / "events.jsonl"
    turn = json.loads(_record("assistant.turn_start"))
    if stamp is None:
        del turn["timestamp"]
    else:
        turn["timestamp"] = stamp
    log.write_text(json.dumps(turn) + "\n", "utf-8")
    async with _watching(bridge_dir) as told:
        # An earlier launch can have written this one.
        await _stays(lambda: not told and terminal.running)
        with log.open("a", encoding="utf-8") as file:
            file.write(json.dumps(turn) + "\n")
        await _until(lambda: told)
    assert terminal.ended == 1 and copilot_hook_switch.HOOK_NOT_RUN in told[0]


async def test_a_turn_in_the_recording_copilot_changed_to_counts(
    tmp_path: Path, bridge_dir: Path, terminal: _Terminal, hooks: CopilotHooks
) -> None:
    """/clear before the first message starts another recording."""
    first = _recording(bridge_dir.parent, "first")
    (first / "inuse.1.lock").write_text("", "utf-8")
    async with _watching(bridge_dir) as told:
        await _stays(lambda: not told, 0.05)
        second = _recording(bridge_dir.parent, "second")
        (second / "inuse.1.lock").write_text("", "utf-8")
        (first / "inuse.1.lock").unlink()
        (second / "events.jsonl").write_text(_record("assistant.turn_start"), "utf-8")
        await _until(lambda: told)
    assert terminal.ended == 1
