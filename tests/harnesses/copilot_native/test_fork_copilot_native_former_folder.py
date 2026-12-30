"""The bridge folders, which hold logins, moved from the temp folder to the data folder on Windows.

Covers ``omnigent._fork.copilot_native_windows`` and the clean-up of the former folders.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from omnigent._fork import copilot_native_windows as windows
from omnigent._fork.copilot_native_policy import _forget_earlier_terminal
from omnigent.harnesses.copilot_native import bridge, forwarder
from omnigent.inner.native_attachments import attachment_cache_dir
from omnigent.native.windows_bridge_cleanup import former_copilot_folder
from tests._helpers.windows_reparse_points import link_directory

pytestmark = pytest.mark.windows_only

_SESSION = "session-1"
_NOT_RUNNING = SimpleNamespace(terminal_registry=None)


@pytest.fixture(autouse=True)
def _folders(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "temp").mkdir()
    (tmp_path / "data").mkdir()
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path / "temp"))
    monkeypatch.setenv("OMNIGENT_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(bridge, "_BRIDGE_ROOT", tmp_path / "data" / "copilot-native")


@pytest.fixture
def killed(monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    """The folders whose terminal was ended."""
    folders: list[Path] = []
    monkeypatch.setattr(bridge, "kill_session", folders.append)
    return folders


def _former(session: str = _SESSION) -> Path:
    """A folder as an older version left it, with a terminal and a read position."""
    folder = former_copilot_folder(bridge.bridge_dir_for_session_id(session))
    assert folder is not None
    for path in (folder.parent.parent, folder.parent, folder):
        windows._make_private(path)
    (folder / "bridge.json").write_text('{"token": "former"}', encoding="utf-8")
    target = {"socket_path": "sock", "tmux_target": "cop:0.0"}
    (folder / "tmux.json").write_text(json.dumps(target), encoding="utf-8")
    state = {"offset": 7, "seen_uuids": ["a"]}
    (folder / forwarder._STATE_FILE).write_text(json.dumps(state), encoding="utf-8")
    return folder


def test_the_relay_accepts_a_folder_in_the_data_folder(tmp_path: Path) -> None:
    """The relay gets only the variables of its entry, and works the root out again."""
    data = tmp_path / "it's Å data"
    data.mkdir()
    probe = (
        "import sys, json\n"
        "from omnigent.harnesses.copilot_native import bridge\n"
        "folder = bridge.bridge_dir_for_session_id('s')\n"
        "bridge.prepare_bridge_files(folder)\n"
        "print(json.dumps([str(folder), bridge.build_mcp_server_entry(folder)['env']]))\n"
    )
    system = {name: os.environ[name] for name in ("SYSTEMROOT", "PATH", "USERPROFILE", "TEMP")}
    first = subprocess.run(
        [sys.executable, "-c", probe],
        env={**system, "OMNIGENT_DATA_DIR": str(data), "PYTHONUTF8": "1"},
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    folder, entry_env = json.loads(first.stdout.splitlines()[-1])
    assert Path(folder).parent == data / "copilot-native"
    relay = (
        "import sys\n"
        "from pathlib import Path\n"
        "from omnigent.harnesses.claude_native.bridge import _ensure_secure_dir\n"
        "_ensure_secure_dir(Path(sys.argv[1]))\n"
    )
    second = subprocess.run(
        [sys.executable, "-I", "-c", relay, folder],
        env={**system, **entry_env},
        capture_output=True,
        text=True,
        check=False,
    )
    assert second.returncode == 0, second.stderr


def test_a_start_leaves_the_former_folder_and_keeps_the_position(killed: list[Path]) -> None:
    former, folder = _former(), bridge.bridge_dir_for_session_id(_SESSION)

    _forget_earlier_terminal(_SESSION, folder, _NOT_RUNNING)

    assert killed == []
    assert not former.exists()
    assert forwarder._read_state(folder).offset == 7
    assert [path.name for path in folder.iterdir()] == [forwarder._STATE_FILE]
    assert bridge._is_owner_only(folder)


def test_a_position_in_the_new_folder_wins(killed: list[Path]) -> None:
    folder = bridge.bridge_dir_for_session_id(_SESSION)
    bridge.prepare_bridge_files(folder)
    forwarder._write_state(folder, forwarder._ForwardState(offset=9, seen_uuids=["b"]))
    former = _former()

    _forget_earlier_terminal(_SESSION, folder, _NOT_RUNNING)

    assert not former.exists()
    assert forwarder._read_state(folder).offset == 9


def test_a_former_folder_that_others_could_write_to_is_not_read(killed: list[Path]) -> None:
    former, folder = _former(), bridge.bridge_dir_for_session_id(_SESSION)
    subprocess.run(
        ["icacls", str(former), "/grant", "*S-1-1-0:(OI)(CI)F"], check=True, capture_output=True
    )

    _forget_earlier_terminal(_SESSION, folder, _NOT_RUNNING)

    assert killed == [] and not folder.exists()
    assert former.exists()


def test_an_address_that_others_could_have_written_does_not_survive_the_start(
    killed: list[Path],
) -> None:
    folder = bridge.bridge_dir_for_session_id(_SESSION)
    bridge.write_tmux_target(folder, socket_path=Path("sock"), tmux_target="another:0.0")
    subprocess.run(
        ["icacls", str(folder), "/grant", "*S-1-1-0:(OI)(CI)F"], check=True, capture_output=True
    )

    _forget_earlier_terminal(_SESSION, folder, _NOT_RUNNING)

    assert killed == [] and bridge.read_tmux_info(folder) is None
    assert not (folder / "tmux.json").exists()


def test_a_running_terminal_is_left_alone(killed: list[Path]) -> None:
    former = _former()
    terminals = SimpleNamespace(get=lambda *_names: SimpleNamespace(running=True))

    _forget_earlier_terminal(
        _SESSION,
        bridge.bridge_dir_for_session_id(_SESSION),
        SimpleNamespace(terminal_registry=terminals),
    )

    assert killed == [] and former.exists()


def test_the_sweep_removes_every_former_folder_that_no_program_uses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from omnigent.host import windows_stale_temp_dirs as sweep

    used, stopped, recent = _former("used"), _former("stopped"), _former("recent")
    old = time.time() - 2 * sweep.STALE_AFTER_S
    for folder in (used, stopped):
        for path in (*folder.iterdir(), folder):
            os.utime(path, (old, old))
    copilot = sweep.LiveProcess(cmdline=("copilot.exe", str(used / "plugin")), environ={})
    monkeypatch.setattr(sweep, "read_live_processes", lambda: [copilot])

    sweep.reap_stale_runner_temp()

    assert not stopped.exists()
    assert used.exists() and recent.exists()


@pytest.mark.parametrize("linked", ["copilot-native", "its parent"])
def test_nothing_behind_a_link_at_the_former_root_is_touched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, killed: list[Path], linked: str
) -> None:
    from omnigent.host import windows_stale_temp_dirs as sweep

    former = _former()
    link = former.parent if linked == "copilot-native" else former.parent.parent
    target = tmp_path / "elsewhere"
    link.rename(target)
    subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(link), str(target)], check=True, capture_output=True
    )
    kept = former.resolve()
    old = time.time() - 2 * sweep.STALE_AFTER_S
    for path in (*kept.iterdir(), kept):
        os.utime(path, (old, old))
    monkeypatch.setattr(sweep, "read_live_processes", list)

    sweep.reap_stale_runner_temp()
    _forget_earlier_terminal(_SESSION, bridge.bridge_dir_for_session_id(_SESSION), _NOT_RUNNING)

    assert killed == [] and (kept / "tmux.json").is_file()


async def test_deleting_a_session_removes_its_former_folder_and_attachments(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from unittest.mock import AsyncMock

    from omnigent.native import windows_bridge_cleanup

    monkeypatch.setattr(windows_bridge_cleanup, "_prune_login_keys", lambda: None)
    former, other = _former(), _former("another")
    caches = [attachment_cache_dir(folder) for folder in (former, other)]
    for cache in caches:
        cache.mkdir(parents=True)
    delete = windows_bridge_cleanup.wrap_delete_native_bridge_dirs(AsyncMock(), None)

    await delete(server_client=None, session_id=_SESSION)

    assert not former.exists() and not caches[0].exists()
    assert other.exists() and caches[1].exists()


async def test_deleting_a_session_keeps_the_attachments_behind_a_link(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from unittest.mock import AsyncMock

    from omnigent.native import windows_bridge_cleanup

    monkeypatch.setattr(windows_bridge_cleanup, "_prune_login_keys", lambda: None)
    elsewhere = _former("another")
    cache = attachment_cache_dir(elsewhere)
    cache.mkdir(parents=True)
    link = former_copilot_folder(bridge.bridge_dir_for_session_id(_SESSION))
    assert link is not None
    link_directory(link, elsewhere)
    delete = windows_bridge_cleanup.wrap_delete_native_bridge_dirs(AsyncMock(), None)

    await delete(server_client=None, session_id=_SESSION)

    assert not link.is_junction()
    assert cache.is_dir() and (elsewhere / "bridge.json").is_file()
