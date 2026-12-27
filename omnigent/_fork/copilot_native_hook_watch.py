"""Stop a native Copilot session that may have lost the hook to Omnigent's policies.

Copilot reads a repository's settings again at /clear, /new and /cd. A file that switches hooks
off, and that came after the launch, then takes the policy hook away without a sign: from there
on no call reaches the hook, so the hook cannot notice it. The runner therefore looks at those
files itself. From the first sight of one, no message goes in and no turn goes on until the
session is started again, because removing the file does not bring the hook back.
"""

from __future__ import annotations

import contextlib
import functools
import logging
from collections.abc import Awaitable, Callable
from pathlib import Path

_logger = logging.getLogger(__name__)

# The runner writes it; whoever types a message, in another process, reads it.
_LOST_FILE = "hooks-lost"
_LOOK_S = 2.0
_STOP_S = 0.5
# A file that is just being written looks damaged.
_WRITTEN_S = 1.0

# In the runner: the settings files each session's Copilot reads, by its bridge folder.
_watched: dict[Path, list[Path]] = {}


def watch_from(bridge_dir: Path, folder: Path) -> None:
    """Begin a launch in *folder*, whose files the launch has just checked."""
    from omnigent.inner.copilot_hook_switch import settings_files

    _watched[bridge_dir] = list(settings_files(folder))
    (bridge_dir / _LOST_FILE).unlink(missing_ok=True)


def refusal(bridge_dir: Path) -> str | None:
    """Return why no message may go to Copilot any more, ``None`` when one may."""
    try:
        return (bridge_dir / _LOST_FILE).read_text(encoding="utf-8")
    except FileNotFoundError:
        return None


async def keep_policies(
    bridge_dir: Path,
    current_folder: Callable[[], str | None],
    tell: Callable[[str], Awaitable[None]],
) -> None:
    """Watch until this launch is replaced or the task is cancelled.

    :param current_folder: Returns the folder Copilot recorded last, ``None`` for the first one.
    :param tell: Shows a person the reason once.
    """
    import asyncio

    watched = _watched.get(bridge_dir)
    reason = last_folder = None
    # A new launch brings a new list, and its own task.
    while watched is not None and _watched.get(bridge_dir) is watched:
        try:
            if reason is None:
                folder = current_folder()
                if folder and folder != last_folder:
                    await asyncio.to_thread(_also_watch, watched, Path(folder))
                    last_folder = folder
                reason = await _switched_off(watched)
                if reason is not None:
                    _lose(bridge_dir, reason)
                    await tell(reason)
            else:
                await asyncio.to_thread(_stop_open_turn, bridge_dir, reason)
        except Exception:
            _logger.exception("copilot-native: could not watch the hooks of %s", bridge_dir)
        await asyncio.sleep(_LOOK_S if reason is None else _STOP_S)


def _also_watch(watched: list[Path], folder: Path) -> None:
    from omnigent.inner.copilot_hook_switch import settings_files

    watched += [path for path in settings_files(folder) if path not in watched]


async def _switched_off(watched: list[Path]) -> str | None:
    import asyncio

    from omnigent.inner.copilot_hook_switch import hook_switch_reason

    if await asyncio.to_thread(_first_switch, watched) is None:
        return None
    await asyncio.sleep(_WRITTEN_S)
    path = await asyncio.to_thread(_first_switch, watched)
    return None if path is None else f"{hook_switch_reason(path)}, then start the session again."


def _first_switch(watched: list[Path]) -> Path | None:
    for path in watched:
        with contextlib.suppress(OSError):
            stat = path.stat()
            if _switches_off(path, stat.st_mtime_ns, stat.st_size):
                return path
    return None


@functools.lru_cache(maxsize=256)
def _switches_off(path: Path, _changed: int, _size: int) -> bool:
    """Read a file only when it has changed: it is the person's, and other programs write it."""
    from omnigent.inner.copilot_hook_switch import may_switch_off

    return may_switch_off(path)


def _lose(bridge_dir: Path, reason: str) -> None:
    (bridge_dir / _LOST_FILE).write_text(reason, encoding="utf-8")


def _stop_open_turn(bridge_dir: Path, reason: str) -> None:
    from omnigent._fork.copilot_native_pane import _stoppable
    from omnigent.harnesses.copilot_native import bridge

    # The agent can delete it.
    if refusal(bridge_dir) != reason:
        _lose(bridge_dir, reason)
    pane = bridge.capture_copilot_pane(bridge_dir)
    if pane and _stoppable(pane, bridge):
        bridge.inject_interrupt(bridge_dir)
