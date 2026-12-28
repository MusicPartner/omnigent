"""The bridge folder in TEMP belongs to one Windows account, also when TEMP is shared."""

from __future__ import annotations

import asyncio
import re
import subprocess
from pathlib import Path
from threading import Event
from typing import Any

import pytest

import omnigent.cli  # noqa: F401  (installs the fork patches)
from omnigent.harnesses.claude_native import bridge
from omnigent.host import windows_stale_temp_dirs as sweep
from omnigent.inner import windows_private_path
from omnigent.inner.claude_sdk_key_file import _WindowsOwnerAcl
from omnigent.native import native_bridge_common

pytestmark = pytest.mark.windows_only


@pytest.fixture(params=["*S-1-1-0:(OI)(CI)F", "*S-1-5-11:(OI)(CI)M"], ids=["full", "modify"])
def shared(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> Path:
    """The folder ``omnigent-<id>`` in a TEMP that every account may write to."""
    # "modify" is a TEMP on a drive for data, whose rights do not include setting an owner.
    subprocess.run(
        ["icacls", str(tmp_path), "/inheritance:r", "/grant", request.param],
        check=True,
        capture_output=True,
    )
    shared = tmp_path / bridge._BRIDGE_ROOT_PARENT.name
    monkeypatch.setattr(bridge, "_TRUSTED_PARENT", tmp_path)
    monkeypatch.setattr(bridge, "_BRIDGE_ROOT", shared / "claude-native")
    return shared


def _rights(path: Path) -> list[str]:
    """The rights of each account that has any, without the inheritance marks."""
    listing = subprocess.run(
        ["icacls", str(path)], check=True, capture_output=True, text=True, errors="replace"
    ).stdout
    return re.findall(r":(?:\((?:OI|CI|I)\))*(\([A-Z,]+\))", listing)


def _owned_by_another_account(monkeypatch: pytest.MonkeyPatch, folder: Path) -> None:
    """Report *folder* as another account's until this account makes a new one."""
    theirs = folder.stat().st_ino
    monkeypatch.setattr(
        windows_private_path, "owned_by_this_user", lambda path: path.stat().st_ino != theirs
    )


def test_a_new_session_folder_is_private(shared: Path) -> None:
    session = shared / "claude-native" / "session"
    bridge._ensure_secure_dir(session)
    for path in (shared, shared / "claude-native", session):
        assert _rights(path) == ["(F)"], path


@pytest.mark.parametrize("linked", ["shared", "root", "session"])
def test_a_junction_to_a_folder_of_someone_else_is_refused(
    shared: Path, tmp_path: Path, linked: str
) -> None:
    import _winapi

    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    session = shared / "claude-native" / "session"
    link = {"shared": shared, "root": session.parent, "session": session}[linked]
    link.parent.mkdir(parents=True, exist_ok=True)
    _winapi.CreateJunction(str(elsewhere), str(link))
    with pytest.raises(RuntimeError, match="link or junction"):
        bridge._ensure_secure_dir(session)
    assert list(elsewhere.iterdir()) == []


def test_an_older_versions_folder_becomes_private_and_keeps_its_sessions(shared: Path) -> None:
    running = shared / "claude-native" / "running"
    running.mkdir(parents=True)
    (running / "bridge.json").write_text('{"token": "kept"}', encoding="utf-8")
    others = _rights(running / "bridge.json")
    bridge._ensure_secure_dir(shared / "claude-native" / "session")
    for path in (shared, shared / "claude-native"):
        _WindowsOwnerAcl().verify(path, directory=True)
    # Each session follows when it is opened: all at once takes longer than a start may.
    assert _rights(running / "bridge.json") == others
    bridge._ensure_secure_dir(running)
    _WindowsOwnerAcl().verify(running, directory=True)
    _WindowsOwnerAcl().verify(running / "bridge.json", directory=False)
    assert (running / "bridge.json").read_text(encoding="utf-8") == '{"token": "kept"}'


def _planted(folder: Path) -> list[Path]:
    """A file and a folder in *folder* whose own rights let every account write."""
    planted = [folder / "planted.json", folder / "planted"]
    planted[0].write_text("{}", encoding="utf-8")
    planted[1].mkdir()
    for path in planted:
        subprocess.run(
            ["icacls", str(path), "/inheritance:r", "/grant", "*S-1-1-0:F"],
            check=True,
            capture_output=True,
        )
    return planted


def _calls(monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    """Every path whose rights change, in order."""
    calls: list[Path] = []
    protect = windows_private_path.protect_private_path

    def note(path: Path, **options: bool) -> None:
        calls.append(path)
        protect(path, **options)

    monkeypatch.setattr(windows_private_path, "protect_private_path", note)
    return calls


def test_what_was_planted_in_a_session_becomes_private_when_it_is_opened(
    shared: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import _winapi

    session = shared / "claude-native" / "session"
    session.mkdir(parents=True)
    planted = _planted(session)
    (planted[1] / "inner.json").write_text("{}", encoding="utf-8")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "file").write_text("{}", encoding="utf-8")
    # Windows itself passes the rights of a folder on to a file without rights of its own.
    subprocess.run(
        ["icacls", str(elsewhere / "file"), "/inheritance:r", "/grant", "*S-1-1-0:M"],
        check=True,
        capture_output=True,
    )
    before = _rights(elsewhere), _rights(elsewhere / "file")
    _winapi.CreateJunction(str(elsewhere), str(session / "junction"))
    (session / "hard link").hardlink_to(elsewhere / "file")
    calls = _calls(monkeypatch)

    bridge._ensure_secure_dir(session)

    for path in (*planted, planted[1] / "inner.json"):
        _WindowsOwnerAcl().verify(path, directory=path.is_dir())
    assert (_rights(elsewhere), _rights(elsewhere / "file")) == before
    # A folder is closed before its content, so nobody can swap what is in it.
    assert calls.index(session) < calls.index(planted[1]) < calls.index(planted[1] / "inner.json")


def test_a_folder_that_became_a_junction_is_not_followed(
    shared: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import _winapi

    session = shared / "claude-native" / "session"
    session.mkdir(parents=True)
    _file, planted = _planted(session)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "file").write_text("{}", encoding="utf-8")
    before = _rights(elsewhere / "file")
    protect = windows_private_path.protect_private_path

    def swap(path: Path, **options: bool) -> None:
        protect(path, **options)
        if path == planted:
            planted.rmdir()
            _winapi.CreateJunction(str(elsewhere), str(planted))

    monkeypatch.setattr(windows_private_path, "protect_private_path", swap)
    bridge._ensure_secure_dir(session)
    assert _rights(elsewhere / "file") == before


def test_the_other_sessions_do_not_slow_a_start_down(
    shared: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An older version left tens of thousands of files, and a start has ten seconds."""
    root = shared / "claude-native"
    for number in range(20):
        old = root / f"old-{number}"
        old.mkdir(parents=True)
        (old / "bridge.json").write_text("{}", encoding="utf-8")
    calls = _calls(monkeypatch)
    bridge._ensure_secure_dir(root / "session")
    assert set(calls) == {shared, root, root / "session"}


def _old_session(shared: Path, name: str) -> Path:
    """The login file of a session that an older version left open to every account."""
    login = shared / name / "permission_hook.json"
    login.parent.mkdir(parents=True)
    _planted(login.parent)
    login.write_text("login", encoding="utf-8")
    return login


def _is_private(login: Path) -> bool:
    acl = _WindowsOwnerAcl()
    try:
        for path in (login.parent, login.parent / "planted"):
            acl.verify(path, directory=True)
        for path in (login, login.with_name("planted.json")):
            acl.verify(path, directory=False)
    except OSError:
        return False
    return True


def test_the_hourly_sweep_closes_the_sessions_nobody_opens(
    shared: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import _winapi

    names = (
        "claude-native/a",
        "claude-native/b",
        "claude-native/c",
        "claude-native/d",
        "acp-mcp/e",
    )
    first, broken, starting, theirs, relay = (_old_session(shared, name) for name in names)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    before = _rights(elsewhere)
    _winapi.CreateJunction(str(elsewhere), str(shared / "claude-native" / "junction"))
    _owned_by_another_account(monkeypatch, theirs.parent)
    protect = windows_private_path.protect_private_path

    def refuse(path: Path, **options: bool) -> None:
        if path == broken:
            raise PermissionError(5, "Could not restrict the file to the current user")
        protect(path, **options)

    monkeypatch.setattr(windows_private_path, "protect_private_path", refuse)
    with (
        first.open("a", encoding="utf-8") as in_use,
        native_bridge_common._bridge_dir_lock(starting.parent),
    ):
        assert sweep.make_session_folders_private(shared) == 2
        in_use.write(" of a running session")

    assert [_is_private(login) for login in (first, broken, starting, theirs, relay)] == [
        True,
        False,
        False,
        False,
        True,
    ]
    assert first.read_text(encoding="utf-8") == "login of a running session"
    # Another account's folder is not a session of ours, and moving it would repeat each hour.
    assert theirs.exists() and _rights(elsewhere) == before

    monkeypatch.setattr(windows_private_path, "protect_private_path", protect)
    assert sweep.make_session_folders_private(shared) == 2
    assert _is_private(broken) and _is_private(starting)
    calls = _calls(monkeypatch)
    assert sweep.make_session_folders_private(shared) == 0
    assert calls == []


async def test_the_sweep_ends_with_the_host(shared: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    logins = [_old_session(shared, f"claude-native/{name}") for name in "abc"]
    started, go_on = Event(), Event()
    protect = windows_private_path.protect_private_path

    def slow(path: Path, **options: bool) -> None:
        if path.name == "planted.json":
            started.set()
            go_on.wait(10)
        protect(path, **options)

    monkeypatch.setattr(windows_private_path, "protect_private_path", slow)
    monkeypatch.setattr(sweep, "reap_stale_runner_temp", lambda: 1 / 0)
    monkeypatch.setattr(bridge, "_BRIDGE_ROOT_PARENT", shared)
    ended = Event()
    work = sweep.make_session_folders_private

    def note(*args: Any) -> int:
        try:
            return work(*args)
        finally:
            ended.set()

    monkeypatch.setattr(sweep, "make_session_folders_private", note)
    task = asyncio.create_task(sweep.run_stale_temp_sweeps())
    assert await asyncio.to_thread(started.wait, 10)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    go_on.set()
    assert await asyncio.to_thread(ended.wait, 10)
    assert sorted(_is_private(login) for login in logins) == [False, False, True]


def test_a_folder_stays_refused_while_its_content_is_open_to_others(
    shared: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = shared / "claude-native" / "session"
    session.mkdir(parents=True)
    planted, _folder = _planted(session)
    protect = windows_private_path.protect_private_path

    def refuse(path: Path, **options: bool) -> None:
        if path == planted:
            raise PermissionError(5, "Could not restrict planted.json to the current user")
        protect(path, **options)

    monkeypatch.setattr(windows_private_path, "protect_private_path", refuse)
    for _attempt in range(2):
        with pytest.raises(RuntimeError, match=r"planted\.json.*Delete it"):
            bridge._ensure_secure_dir(session)


def test_a_folder_another_account_made_first_is_moved_aside(
    shared: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Also the folder of this user's former account, after a move to another domain."""
    session = shared / "claude-native" / "session"
    session.mkdir(parents=True)
    (session / "bridge.json").write_text('{"token": "planted"}', encoding="utf-8")
    _owned_by_another_account(monkeypatch, shared)
    bridge._ensure_secure_dir(session)
    assert list(session.iterdir()) == []
    assert _rights(shared) == ["(F)"]
    (aside,) = shared.parent.glob(f"{shared.name}.*")
    assert (aside / "claude-native" / "session" / "bridge.json").is_file()


def test_a_folder_of_another_account_that_cannot_move_is_refused(
    shared: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    shared.mkdir()
    _owned_by_another_account(monkeypatch, shared)
    held = (shared / "held").open("w", encoding="utf-8")
    try:
        with pytest.raises(RuntimeError, match="set TEMP to a folder only you can write to"):
            bridge._ensure_secure_dir(shared / "claude-native" / "session")
    finally:
        held.close()
    assert [path.name for path in shared.parent.iterdir()] == [shared.name]
    assert [path.name for path in shared.iterdir()] == ["held"]


def test_a_volume_without_rights_is_refused_and_nothing_moves(
    shared: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnigent.inner.claude_sdk_key_file import _WindowsOwnerAcl

    def unsupported(*_args: object, **_kwargs: object) -> None:
        raise OSError("no ACLs here")

    shared.mkdir()
    _owned_by_another_account(monkeypatch, shared)
    monkeypatch.setattr(_WindowsOwnerAcl, "verify", unsupported)
    with pytest.raises(RuntimeError, match=r"no ACLs here.*Set TEMP to a folder on an NTFS drive"):
        bridge._ensure_secure_dir(shared / "claude-native" / "session")
    assert [path.name for path in shared.parent.iterdir()] == [shared.name]


def test_the_users_data_folder_is_left_alone(
    shared: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Codex keeps its bridge below ``~/.omnigent``, which may be a junction to another drive."""
    import _winapi

    from omnigent.harnesses.codex_native import bridge as codex_bridge

    data = tmp_path / "other drive"
    data.mkdir()
    home = tmp_path / "home"
    home.mkdir()
    _winapi.CreateJunction(str(data), str(home / ".omnigent"))
    before = _rights(data)
    monkeypatch.setattr(codex_bridge, "bridge_root", lambda: home / ".omnigent" / "codex-native")
    bridge._ensure_secure_dir(home / ".omnigent" / "codex-native" / "session")
    assert (data / "codex-native" / "session").is_dir()
    assert _rights(data) == before
