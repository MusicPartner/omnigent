"""The bridge folder in TEMP belongs to one Windows account, also when TEMP is shared."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

import omnigent.cli  # noqa: F401  (installs the fork patches)
from omnigent.harnesses.claude_native import bridge
from omnigent.inner import windows_private_path

pytestmark = pytest.mark.windows_only


@pytest.fixture
def shared(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The folder ``omnigent-<id>`` in a TEMP that every account may write to."""
    _grant_everyone(tmp_path)
    shared = tmp_path / bridge._BRIDGE_ROOT_PARENT.name
    monkeypatch.setattr(bridge, "_TRUSTED_PARENT", tmp_path)
    monkeypatch.setattr(bridge, "_BRIDGE_ROOT", shared / "claude-native")
    return shared


def _grant_everyone(path: Path) -> None:
    subprocess.run(
        ["icacls", str(path), "/grant", "*S-1-1-0:(OI)(CI)F"], check=True, capture_output=True
    )


def _grants(path: Path) -> int:
    """Count the "name:(rights)" entries; a private path has one, the user's own."""
    return subprocess.run(
        ["icacls", str(path)], check=True, capture_output=True, text=True, errors="replace"
    ).stdout.count(":(")


def _owned_by_another_account(monkeypatch: pytest.MonkeyPatch, folder: Path) -> None:
    """Report *folder* as another account's until this account makes a new one."""
    theirs = folder.stat().st_ino
    monkeypatch.setattr(
        windows_private_path, "owned_by_this_user", lambda path: path.stat().st_ino != theirs
    )


def test_a_new_session_folder_is_private(shared: Path) -> None:
    session = shared / "claude-native" / "session"
    bridge._ensure_secure_dir(session)
    assert [_grants(path) for path in (shared, shared / "claude-native", session)] == [1, 1, 1]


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
    assert _grants(running / "bridge.json") > 1
    bridge._ensure_secure_dir(shared / "claude-native" / "session")
    assert _grants(shared) == 1
    assert _grants(running / "bridge.json") == 1
    assert (running / "bridge.json").read_text(encoding="utf-8") == '{"token": "kept"}'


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
    assert _grants(shared) == 1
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
    with pytest.raises(RuntimeError, match="no ACLs here"):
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
    before = _grants(data)
    monkeypatch.setattr(codex_bridge, "bridge_root", lambda: home / ".omnigent" / "codex-native")
    bridge._ensure_secure_dir(home / ".omnigent" / "codex-native" / "session")
    assert (data / "codex-native" / "session").is_dir()
    assert _grants(data) == before
