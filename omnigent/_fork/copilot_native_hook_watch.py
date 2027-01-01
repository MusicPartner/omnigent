"""End a native Copilot terminal that may have lost the hook to Omnigent's policies.

Copilot reads a repository's settings again at /clear, /new and /cd. A file that switches hooks
off, and that came after the launch, then takes the policy hook away without a sign: from there
on no call reaches the hook, so the hook cannot notice it. The runner therefore looks at those
files itself. At the first sight of one it ends the terminal, which ends the background agents
too. The next message starts Copilot again, or is refused while the file is still there.

It does the same when another program changed the plugin that holds the hook, and when Copilot
begins a turn without having called any hook: an organization can allow only its own. The same
look at the recording serves Copilot ACP.
"""

from __future__ import annotations

import contextlib
import logging
import os
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, TypeVar

_logger = logging.getLogger(__name__)
_Value = TypeVar("_Value")

# The runner writes it; whoever types a message, in another process, reads it.
_LOST_FILE = "hooks-lost"
# Written when the terminal ends because its chat continues in a new one: empty, then the id of
# the new chat. The command line that shows the terminal reads it.
CONTINUED_FILE = "continued-in"
_LOOK_S = 0.5
# Until a hook has been called: a first tool call comes a second or more after its turn begins.
_PROOF_S = 0.1
# Copilot ignores a damaged file. One that names the switch, or that we cannot read, gets time
# for its repair.
_DAMAGED_S = 60.0
_RETRY_S = 5.0
# How long the server may take to continue a chat in a new one.
_MOVE_S = 30.0
_PLUGIN_CHANGED = (
    "A program changed the files that let Omnigent check its tool calls. Send your message again: "
    "it starts GitHub Copilot again in this chat."
)
# The recording that Copilot changed to is among those changed last.
_NEWEST_RECORDINGS = 20


@dataclass
class _Watch:
    """What one launch of Copilot reads. The runner looks at it from one thread at a time."""

    files: list[Path]
    folders: set[Path]
    damaged_since: dict[Path, float] = field(default_factory=dict)
    # The recording each process of Copilot writes, by the name of its lock file.
    locks: dict[str, Path] = field(default_factory=dict)
    known: dict[Path, tuple[tuple[int, int], object]] = field(default_factory=dict)
    began: float = field(default_factory=time.time)
    # How far each recording has been read for a turn.
    read: dict[Path, int] = field(default_factory=dict)


@dataclass(frozen=True)
class _Terminal:
    running: Callable[[], bool]
    end: Callable[[], Awaitable[None]]


# In the runner, by bridge folder.
_watches: dict[Path, _Watch] = {}
_terminals: dict[Path, _Terminal] = {}


def set_terminal(
    bridge_dir: Path, *, running: Callable[[], bool], end: Callable[[], Awaitable[None]]
) -> None:
    """Say how to end the session's terminal, before it is launched."""
    _terminals[bridge_dir] = _Terminal(running, end)


def watch_from(bridge_dir: Path, folder: Path) -> None:
    """Begin a launch in *folder*, whose files the launch has just checked."""
    from omnigent.inner.copilot_hook_switch import settings_files

    _watches[bridge_dir] = _Watch(list(settings_files(folder)), {folder})
    (bridge_dir / _LOST_FILE).unlink(missing_ok=True)
    (bridge_dir / CONTINUED_FILE).unlink(missing_ok=True)


def running_since(bridge_dir: Path) -> float | None:
    """When the terminal of *bridge_dir* was launched, also if a later launch found it running."""
    watch = _watches.get(bridge_dir)
    return watch.began if watch else None


def refusal(bridge_dir: Path) -> str | None:
    """Return why no message may go to Copilot any more, ``None`` when one may."""
    try:
        return (bridge_dir / _LOST_FILE).read_text(encoding="utf-8")
    except FileNotFoundError:
        return None


async def continued_chat(session_id: str) -> str | None:
    """The chat that goes on for *session_id*, whose terminal ended; ``None`` without one."""
    import asyncio

    from omnigent.harnesses.copilot_native import bridge

    path = bridge.bridge_dir_for_session_id(session_id) / CONTINUED_FILE
    deadline = time.monotonic() + _MOVE_S
    while time.monotonic() < deadline:
        try:
            chat = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        if chat:
            return chat
        await asyncio.sleep(_LOOK_S)
    return None


def _lose(bridge_dir: Path, why: str) -> str:
    """Let no message into this launch any more; return what the person must do."""
    reason = f"{why} Then send your message again: it starts GitHub Copilot again in this chat."
    (bridge_dir / _LOST_FILE).write_text(reason, encoding="utf-8")
    return reason


def refuse(bridge_dir: Path, path: Path) -> str:
    """Let no message in while *path* switches the hook off; return what the person must do."""
    from omnigent.inner.copilot_hook_switch import hook_switch_reason

    reason = (
        f"{hook_switch_reason(path)}, then send your message again: it starts GitHub Copilot "
        "again in this chat."
    )
    (bridge_dir / _LOST_FILE).write_text(reason, encoding="utf-8")
    return reason


async def keep_policies(
    bridge_dir: Path, recording: Path, tell: Callable[[str], Awaitable[None]]
) -> None:
    """Watch until the hook is lost, the terminal is gone or another launch replaces it.

    :param recording: The folder of the recording that Copilot was started with.
    :param tell: Shows a person the reason once.
    """
    import asyncio

    from omnigent._fork.copilot_native_approvals import hooks_of
    from omnigent.inner.copilot_hook_switch import HOOK_NOT_RUN

    watch, terminal = _watches.get(bridge_dir), _terminals.get(bridge_dir)
    if watch is None or terminal is None:
        return
    reason = None
    while _watches.get(bridge_dir) is watch and (reason or terminal.running()):
        try:
            if reason is None:
                path = await asyncio.to_thread(_look, watch, recording)
                hooks = hooks_of(bridge_dir)
                if path is not None:
                    reason = refuse(bridge_dir, path)
                elif hooks is not None and await asyncio.to_thread(hooks.plugin_was_changed):
                    reason = _PLUGIN_CHANGED
                elif hooks is not None and not hooks.ran:
                    began = await asyncio.to_thread(_turn_began, watch, recording)
                    # Asked again: a hook is called before its turn is recorded.
                    if began and not hooks.ran:
                        reason = _lose(bridge_dir, HOOK_NOT_RUN)
            if reason is not None:
                await terminal.end()
                await tell(f"GitHub Copilot was ended in this session. {reason}")
                return
        except Exception:
            _logger.exception("copilot-native: could not watch the hooks of %s", bridge_dir)
        hooks = hooks_of(bridge_dir)
        unproven = hooks is not None and not hooks.ran
        await asyncio.sleep(
            _RETRY_S if reason else min(_PROOF_S, _LOOK_S) if unproven else _LOOK_S
        )


def _look(watch: _Watch, recording: Path) -> Path | None:
    """Return a file that switches the hook off, or may do so and stays damaged."""
    from omnigent.inner.copilot_hook_switch import (
        person_settings_files,
        person_switches_off,
        settings_files,
        switches_off,
    )

    for path in person_settings_files():
        if _read_when_changed(watch, path, person_switches_off):
            return path
    for folder in _folders(watch, recording) - watch.folders:
        watch.files += [path for path in settings_files(folder) if path not in watch.files]
        watch.folders.add(folder)
    for path in watch.files:
        off = _read_when_changed(watch, path, switches_off)
        if off:
            return path
        if off is not None or not os.path.exists(path):  # also False without access to its folder
            watch.damaged_since.pop(path, None)
        elif (
            time.monotonic() - watch.damaged_since.setdefault(path, time.monotonic()) > _DAMAGED_S
        ):
            return path
    return None


def _turn_began(watch: _Watch, recording: Path) -> bool:
    """Whether Copilot's main agent has begun a turn since this launch."""
    from omnigent._fork.copilot_native_state import _read_bytes, _records

    folders = (recording, *(lock.parent for lock in watch.locks.values()))
    for log in {folder / "events.jsonl" for folder in folders}:
        # What the first look finds can be older than this launch.
        looked = log in watch.read
        start = watch.read.get(log, 0)
        try:
            data = _read_bytes(log, start)
        except FileNotFoundError:
            watch.read[log] = 0
            continue
        except OSError:
            continue
        watch.read[log] = start + data.rfind(b"\n") + 1
        for _, record in _records(data):
            if record.get("type") != "assistant.turn_start":
                continue
            try:
                is_new = datetime.fromisoformat(record["timestamp"]).timestamp() >= watch.began
            except (KeyError, TypeError, ValueError):
                is_new = looked
            if is_new:
                return True
    return False


def _read_when_changed(
    watch: _Watch, path: Path, read: Callable[[Path], _Value | None]
) -> _Value | None:
    """Read *path*, or give what it held; the person's other programs write it too.

    Nothing is kept of a file that cannot be read: another program may only hold it.
    """
    try:
        stat = path.stat()
    except OSError:
        return None
    version = (stat.st_mtime_ns, stat.st_size)
    before, value = watch.known.get(path, (None, None))
    if before != version:
        value = read(path)
        if value is not None:
            watch.known[path] = version, value
    return value  # type: ignore[return-value]


def _folders(watch: _Watch, recording: Path) -> set[Path]:
    """Return where Copilot works now: /clear, /new and /resume change to another recording."""
    for lock in recording.glob("inuse.*.lock"):
        watch.locks.setdefault(lock.name, lock)
    newest = _newest_recordings(recording.parent) if watch.locks else []
    held = set(watch.locks.values())
    for name, lock in watch.locks.items():
        # /new keeps the recording before it open, so its lock stays there too, and may write
        # there once more. So the last lock or message counts, not the last change of a folder.
        written = [path for folder in newest if (path := folder / name).exists()]
        watch.locks[name] = max(written, key=_last_written, default=lock)
        # /resume back to one of them writes nothing before the next message.
        held.update(written)
    found = (
        _read_when_changed(watch, lock.parent / "workspace.yaml", _working_folder) for lock in held
    )
    return {folder for folder in found if folder is not None}


def _last_written(lock: Path) -> float:
    """When the recording of *lock* got the lock or a message."""
    written = 0.0
    for path in (lock, lock.parent / "events.jsonl"):
        with contextlib.suppress(OSError):  # a new chat has no message yet
            written = max(written, path.stat().st_mtime)
    return written


def _newest_recordings(root: Path) -> list[Path]:
    with os.scandir(root) as entries:
        changed = sorted(((entry.stat().st_mtime, entry.path) for entry in entries), reverse=True)
    return [Path(path) for _, path in changed[:_NEWEST_RECORDINGS]]


def read_workspace(workspace_file: Path) -> dict[str, Any]:
    """Return what Copilot notes about a session, empty while it is just writing it."""
    import yaml

    from omnigent.util import yaml_load

    try:
        workspace = yaml_load.load(workspace_file.read_text(encoding="utf-8"))
    except (OSError, ValueError, yaml.YAMLError):
        return {}
    return workspace if isinstance(workspace, dict) else {}


def _working_folder(workspace_file: Path) -> Path | None:
    folder = read_workspace(workspace_file).get("cwd")
    return Path(folder) if isinstance(folder, str) and folder else None
