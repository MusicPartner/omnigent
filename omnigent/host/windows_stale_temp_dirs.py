"""Remove temp directories that dead runners left behind.

A runner that was killed (host crash, forced stop, reboot) never runs its own cleanup, so
its spec cache (``runner-specs-<runner id>-*``), sandbox scratch (``omnigent-osenv-*``),
Codex skill bundles, Copilot policy plugins and terminal dirs stay in the temp folder, and a
Codex bridge dir can
be left holding only ``owner.pid`` after a partial delete. A Copilot bridge dir without a
read position is such a leftover too; one that has it belongs to a session that can resume.
The private home of a Codex SDK session goes with its MCP login key in Credential Manager.

The sweep is conservative. A directory is removed only when it is older than
``STALE_AFTER_S`` and nothing alive can still own it: no running process names it on its
command line or in its environment, and, for a runner spec cache, no running process
carries that runner id. If the process table cannot be read for a process that could be a
runner, nothing is removed.

The same loop makes the session folders that an older version left open private.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import shutil
import tempfile
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from threading import Event

_logger = logging.getLogger(__name__)

STALE_AFTER_S = 3600.0
SWEEP_INTERVAL_S = 3600.0

_RUNNER_SPECS_PREFIX = "runner-specs-"
# Directories no runner marks with an owner; a process that uses one names it.
_UNOWNED_PREFIXES = (
    "omnigent-osenv-",
    "omnigent-codex-skills-",
    "omnigent-codex-title-",
    "omnigent-copilot-policy-",
    "host-skill-bundle-",
)
_TERMINAL_PREFIX = "omnigent-terminal-"


def _is_runner_temp_dir(directory: Path) -> bool:
    return directory.name.startswith(
        (_RUNNER_SPECS_PREFIX, *_UNOWNED_PREFIXES, _TERMINAL_PREFIX)
    ) or (
        directory.name.startswith("omnigent-claude-key-")
        and (_holds_claude_settings(directory) or _is_abandoned_key(directory))
    )


def _is_abandoned_key(directory: Path) -> bool:
    """Whether the session that put a key there is gone.

    Claude gets the path of a plain key in base64, so its command line does not show whether
    the key is in use. The session records itself beside the key; without that record, or with
    rights that only another program gives, the folder stays.
    """
    from omnigent.inner.claude_sdk_key_file import _WindowsOwnerAcl
    from omnigent.inner.terminal import _process_alive
    from omnigent.native import owner_claim

    claim = owner_claim.read_owner_claim(directory)
    if claim is None or not owner_claim.owner_is_gone(claim, process_alive=_process_alive):
        return False
    try:
        _WindowsOwnerAcl().verify(directory, directory=True)
    except OSError:
        return False
    return True


def _holds_claude_settings(directory: Path) -> bool:
    """Whether a Claude SDK session on a project's connection put its settings there.

    Its command line names them.
    """
    try:
        with (directory / "key").open("rb") as file:
            return file.read(1) == b"{"
    except OSError:
        return False


def _is_copilot_leftover(directory: Path) -> bool:
    from omnigent.harnesses.copilot_native.forwarder import _STATE_FILE

    return not directory.name.startswith(".") and not (directory / _STATE_FILE).exists()


@dataclass(frozen=True)
class LiveProcess:
    """One running process as the sweep sees it.

    :param cmdline: Command line arguments, e.g. ``("python.exe", "-m", "omnigent")``.
    :param environ: Environment, or ``None`` when it could not be read.
    """

    cmdline: tuple[str, ...]
    environ: Mapping[str, str] | None

    @property
    def text(self) -> str:
        """Lowercase command line and environment values, for name lookups."""
        values = [*self.cmdline, *(self.environ or {}).values()]
        return "\n".join(values).lower()

    @property
    def could_be_runner(self) -> bool:
        """Whether an unreadable environment could hide a runner or its harness."""
        return self.environ is None and any(
            word in " ".join(self.cmdline).lower() for word in ("python", "omnigent", "node")
        )


def read_live_processes() -> list[LiveProcess]:
    """Return the running processes with command line and environment. Blocking.

    A process that exits while it is read is skipped; one whose environment is denied
    keeps ``environ=None``.
    """
    import psutil

    processes: list[LiveProcess] = []
    for process in psutil.process_iter():
        try:
            cmdline = tuple(process.cmdline())
        except (psutil.NoSuchProcess, psutil.ZombieProcess):
            continue
        except psutil.Error:
            cmdline = ()
        try:
            environ: Mapping[str, str] | None = process.environ()
        except (psutil.NoSuchProcess, psutil.ZombieProcess):
            continue
        except psutil.Error:
            environ = None
        processes.append(LiveProcess(cmdline=cmdline, environ=environ))
    return processes


def _age_s(directory: Path, now: float) -> float | None:
    """Seconds since *directory* or its newest entry changed, or ``None`` if unreadable."""
    try:
        newest = directory.stat().st_mtime
        for child in directory.iterdir():
            newest = max(newest, child.lstat().st_mtime)
    except OSError:
        return None
    return now - newest


def _runner_id_of(directory_name: str) -> str:
    """Return the runner id in ``runner-specs-<runner id>-<random>``."""
    return directory_name.removeprefix(_RUNNER_SPECS_PREFIX).rsplit("-", 1)[0]


def _owner_is_alive(
    directory: Path, processes: Iterable[LiveProcess], runner_id_env_var: str
) -> bool:
    name = directory.name.lower()
    runner_id = (
        _runner_id_of(directory.name) if directory.name.startswith(_RUNNER_SPECS_PREFIX) else ""
    )
    for process in processes:
        if name in process.text:
            return True
        if runner_id and (process.environ or {}).get(runner_id_env_var) == runner_id:
            return True
    return False


def sweep_stale_temp_dirs(
    temp_root: Path,
    *,
    now: float | None = None,
    stale_after_s: float = STALE_AFTER_S,
    processes: Callable[[], list[LiveProcess]] = read_live_processes,
    terminal_owner_is_live: Callable[[Path], bool] | None = None,
    is_candidate: Callable[[Path], bool] = _is_runner_temp_dir,
) -> int:
    """Remove stale runner temp dirs under *temp_root* whose owner is gone. Blocking.

    :param temp_root: The temp folder, e.g. ``Path(tempfile.gettempdir())``.
    :param now: Current time in epoch seconds; defaults to the wall clock.
    :param stale_after_s: Minimum age, e.g. ``3600.0``.
    :param processes: Reads the process table; called once, and only when a directory is
        old enough to need an owner check.
    :param terminal_owner_is_live: Whether a terminal dir's recorded owner still runs;
        terminal dirs with a live owner are kept. ``None`` keeps none of them alive by claim.
    :param is_candidate: Which directories under *temp_root* the sweep may remove.
    :returns: The number of directories removed.
    """
    from omnigent.runner.identity import RUNNER_ID_ENV_VAR

    current = time.time() if now is None else now
    candidates: list[Path] = []

    def is_stale(directory: Path) -> bool:
        age = _age_s(directory, current)
        return is_candidate(directory) and age is not None and age >= stale_after_s

    try:
        entries = list(temp_root.iterdir())
    except OSError:
        return 0
    for entry in entries:
        if entry.is_symlink() or not entry.is_dir() or not is_candidate(entry):
            continue
        if entry.name.startswith(_TERMINAL_PREFIX) and terminal_owner_is_live is not None:
            if terminal_owner_is_live(entry):
                continue
        if is_stale(entry):
            candidates.append(entry)
    if not candidates:
        return 0
    table = processes()
    if any(process.could_be_runner for process in table):
        _logger.info("Stale temp sweep skipped: a process environment could not be read")
        return 0
    removed = 0
    for entry in candidates:
        # Reading the process table takes seconds, in which a session can take its dir back.
        if _owner_is_alive(entry, table, RUNNER_ID_ENV_VAR) or not is_stale(entry):
            continue
        shutil.rmtree(entry, ignore_errors=True)
        if entry.exists():
            _logger.info("Could not fully remove stale temp dir %s; will retry", entry.name)
            continue
        _logger.info("Removed stale runner temp dir %s", entry.name)
        removed += 1
    return removed


def sweep_empty_bridge_dirs(
    bridge_root: Path,
    *,
    now: float | None = None,
    stale_after_s: float = STALE_AFTER_S,
    process_alive: Callable[[int], bool],
) -> int:
    """Remove bridge dirs holding only ``owner.pid`` whose owner process is gone.

    Such a dir is what a partial delete leaves (a file inside was still open): it holds
    no bridge token, config or resume state, so nothing is lost.

    :param bridge_root: A harness bridge root, e.g. ``~/.omnigent/codex-native``.
    :param now: Current time in epoch seconds; defaults to the wall clock.
    :param stale_after_s: Minimum age of the marker, e.g. ``3600.0``.
    :param process_alive: Liveness predicate for the recorded pid.
    :returns: The number of directories removed.
    """
    from omnigent.native.native_bridge_common import (
        OWNER_PID_FILENAME,
        _try_bridge_dir_cleanup_lock,
    )

    if not bridge_root.is_dir():
        return 0
    current = time.time() if now is None else now
    removed = 0
    for entry in bridge_root.iterdir():
        marker = entry / OWNER_PID_FILENAME
        try:
            if entry.name.startswith(".") or not entry.is_dir() or entry.is_symlink():
                continue
            if [child.name for child in entry.iterdir()] != [OWNER_PID_FILENAME]:
                continue
            if current - marker.stat().st_mtime < stale_after_s:
                continue
            pid = int(marker.read_text(encoding="utf-8").split()[0])
        except (OSError, ValueError, IndexError):
            continue
        if process_alive(pid):
            continue
        with _try_bridge_dir_cleanup_lock(entry) as acquired:
            # Preparation holds this lock while it fills the dir; recheck what it may add.
            if not acquired or [child.name for child in entry.iterdir()] != [OWNER_PID_FILENAME]:
                continue
            shutil.rmtree(entry, ignore_errors=True)
        if not entry.exists():
            _logger.info("Removed empty bridge dir %s", entry.name)
            removed += 1
    return removed


def reap_stale_runner_temp() -> int:
    """Sweep this machine's temp folder and its Copilot and Codex bridge roots."""
    from omnigent.harnesses.codex_native import bridge as codex_bridge
    from omnigent.harnesses.copilot_native import bridge as copilot_bridge
    from omnigent.inner import codex_staging
    from omnigent.inner.codex_windows_mcp_login import prune_shared_mcp_logins
    from omnigent.inner.terminal import _process_alive
    from omnigent.native import owner_claim
    from omnigent.native.windows_bridge_cleanup import former_copilot_root
    from omnigent.terminals.psmux import PSMUX_OWNER_FILENAME

    def terminal_owner_is_live(directory: Path) -> bool:
        # A readable claim whose owner is not proven gone still belongs to someone.
        claim = owner_claim.read_owner_claim(directory, filename=PSMUX_OWNER_FILENAME)
        return claim is not None and not owner_claim.owner_is_gone(
            claim, process_alive=_process_alive
        )

    removed = sweep_stale_temp_dirs(
        Path(tempfile.gettempdir()),
        processes=read_live_processes,
        terminal_owner_is_live=terminal_owner_is_live,
    )
    removed += sweep_stale_temp_dirs(
        copilot_bridge.bridge_root(),
        processes=read_live_processes,
        is_candidate=_is_copilot_leftover,
    )
    if former := former_copilot_root():
        # An older version kept them here, with logins. A Copilot that still runs names its own;
        # a stopped session goes on in a new folder, behind what its recording holds.
        removed += sweep_stale_temp_dirs(
            former,
            processes=read_live_processes,
            is_candidate=lambda entry: not entry.name.startswith("."),
        )
    homes = sweep_stale_temp_dirs(
        codex_staging._staging_root_path(),
        processes=read_live_processes,
        # A running Codex names its home in its environment.
        is_candidate=lambda entry: entry.name.startswith(codex_staging.CODEX_HOME_PREFIX),
    )
    if homes:
        prune_shared_mcp_logins()
    removed += sweep_empty_bridge_dirs(codex_bridge.bridge_root(), process_alive=_process_alive)
    return removed + homes


def _close_own_folder(folder: Path, *, content: bool) -> bool:
    """Make *folder* private, unless it is another account's, in preparation or fails."""
    from omnigent.harnesses.claude_native.windows_bridge import keep_directory_private
    from omnigent.inner import windows_private_path
    from omnigent.native.native_bridge_common import _try_bridge_dir_cleanup_lock
    from omnigent.windows_reparse import is_link_or_reparse

    try:
        if is_link_or_reparse(folder) or not windows_private_path.owned_by_this_user(folder):
            return False
        with (
            _try_bridge_dir_cleanup_lock(folder)
            if content
            else contextlib.nullcontext(True) as free
        ):
            if free:
                keep_directory_private(folder, content=content)
            return free
    except (OSError, RuntimeError) as exc:
        _logger.warning("Could not make %s private; will retry: %s", folder.name, exc)
        return False


def make_session_folders_private(shared: Path, stopped: Event | None = None) -> int:
    """Close the session folders in *shared* that an older version left open. Blocking.

    A start closes only its own session's folder. The others hold a login too, and nobody may
    open them again. Only rights change, so a running session goes on; one that is being
    prepared has its lock and is left.

    :param shared: The folder ``omnigent-<id>`` in the temp folder.
    :param stopped: Set when the host ends, which waits for this thread.
    :returns: The number of session folders that became private.
    """
    from omnigent.inner.claude_sdk_key_file import _WindowsOwnerAcl
    from omnigent.native.native_bridge_common import _LOCK_DIR_NAME

    if not _close_own_folder(shared, content=False):
        return 0
    acl = _WindowsOwnerAcl()
    closed = 0
    for harness in [entry for entry in shared.iterdir() if entry.is_dir()]:
        if not _close_own_folder(harness, content=False):
            continue
        for session in [entry for entry in harness.iterdir() if entry.is_dir()]:
            if stopped is not None and stopped.is_set():
                return closed
            if session.name == _LOCK_DIR_NAME:
                continue
            with contextlib.suppress(OSError):
                acl.verify(session, directory=True)
                continue
            closed += _close_own_folder(session, content=True)
    return closed


async def run_stale_temp_sweeps(*, interval_s: float = SWEEP_INTERVAL_S) -> None:
    """Sweep at once, then every *interval_s*, until cancelled."""
    from omnigent.harnesses.claude_native import bridge

    stopped = Event()
    try:
        while True:
            for sweep in (
                reap_stale_runner_temp,
                partial(make_session_folders_private, bridge._BRIDGE_ROOT_PARENT, stopped),
            ):
                try:
                    await asyncio.to_thread(sweep)
                except Exception:
                    _logger.warning("Stale runner temp sweep failed", exc_info=True)
            await asyncio.sleep(interval_s)
    finally:
        stopped.set()
