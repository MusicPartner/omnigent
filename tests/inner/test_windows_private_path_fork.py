"""Owner-only ACLs for bridge directories and the Pi MCP private files."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from omnigent.inner import windows_private_path
from omnigent.inner.claude_sdk_key_file import _WindowsOwnerAcl
from omnigent.native import native_bridge_common
from tests._helpers.windows_reparse_points import link_directory

pytestmark = pytest.mark.skipif(os.name != "nt", reason="NTFS ACLs")


def _is_private(path: Path, *, directory: bool) -> bool:
    try:
        _WindowsOwnerAcl().verify(path, directory=directory)
    except OSError:
        return False
    return True


def test_inherited_acl_is_not_private_until_protected(tmp_path: Path) -> None:
    target = tmp_path / "bridge"
    target.mkdir()
    assert not _is_private(target, directory=True)
    windows_private_path.protect_private_path(target, directory=True)
    assert _is_private(target, directory=True)


def test_open_directory_accepts_an_owner_only_directory(tmp_path: Path) -> None:
    target = tmp_path / "bridge"
    target.mkdir()
    windows_private_path.protect_private_path(target, directory=True)
    assert windows_private_path.open_directory(target) == target


def test_open_directory_refuses_a_junction(tmp_path: Path) -> None:
    target = tmp_path / "bridge"
    target.mkdir()
    windows_private_path.protect_private_path(target, directory=True)
    link_directory(tmp_path / "linked", target)
    with pytest.raises(OSError, match="reparse"):
        windows_private_path.open_directory(tmp_path / "linked")


def test_open_directory_refuses_a_regular_file(tmp_path: Path) -> None:
    (tmp_path / "file").write_text("x")
    with pytest.raises(OSError, match="not a directory"):
        windows_private_path.open_directory(tmp_path / "file")


@pytest.fixture
def data_drive(tmp_path: Path) -> Path:
    """A folder with the rights of a second drive: users get Modify, not full control."""
    import subprocess

    drive = tmp_path / "drive"
    drive.mkdir()
    subprocess.run(
        ["icacls", str(drive), "/inheritance:r", "/grant", "*S-1-5-11:(OI)(CI)M"],
        check=True,
        capture_output=True,
    )
    return drive


@pytest.mark.parametrize("directory", [False, True])
def test_a_path_on_a_data_drive_is_protected(data_drive: Path, directory: bool) -> None:
    target = data_drive / "target"
    if directory:
        target.mkdir()
    else:
        target.write_text("key", encoding="ascii")
    windows_private_path.protect_private_path(target, directory=directory)
    assert _is_private(target, directory=directory)


def test_a_server_creates_its_key_file_on_a_data_drive(data_drive: Path) -> None:
    from omnigent.stores.credential_store import local_cipher

    path = data_drive / "omnigent" / "credential.key"
    key = local_cipher._read_key_file(path)
    assert local_cipher._read_key_file(path) == key
    assert _is_private(path, directory=False)


def test_children_of_a_protected_directory_inherit_owner_only(tmp_path: Path) -> None:
    target = tmp_path / "bridge"
    target.mkdir()
    windows_private_path.protect_private_path(target, directory=True)
    child = target / "state.json"
    child.write_text("{}", encoding="utf-8")
    sub = target / "inbox"
    sub.mkdir()
    # Inherited ACEs carry the inherited flag, so the strict verifier rejects them;
    # what matters is that nobody else is granted access.
    assert _owner_only_grants(child)
    assert _owner_only_grants(sub)


def _owner_only_grants(path: Path) -> bool:
    import subprocess

    out = subprocess.run(
        ["icacls", str(path)], check=True, capture_output=True, text=True
    ).stdout.splitlines()
    grants = [line for line in out if "(" in line and ":" in line]
    return len(grants) == 1


def test_bridge_preparation_lock_protects_the_prepared_directory(tmp_path: Path) -> None:
    bridge = tmp_path / "bridge"
    with native_bridge_common.bridge_dir_preparation_lock(bridge):
        bridge.mkdir()
        assert not _is_private(bridge, directory=True)
    assert _is_private(bridge, directory=True)


def test_bridge_preparation_lock_tolerates_a_missing_directory(tmp_path: Path) -> None:
    with native_bridge_common.bridge_dir_preparation_lock(tmp_path / "never-made"):
        pass


def test_failed_preparation_is_not_masked(tmp_path: Path) -> None:
    with (
        pytest.raises(RuntimeError, match="boom"),
        native_bridge_common.bridge_dir_preparation_lock(tmp_path / "b"),
    ):
        raise RuntimeError("boom")
