"""Session-environment deletes and no-follow reads on Windows, which lacks ``dir_fd``."""

from __future__ import annotations

import errno
import os
import stat
from pathlib import Path

import pytest

from omnigent.inner import os_env
from omnigent.inner.sandbox import SandboxPolicy
from omnigent.inner.windows_os_delete import delete_beneath
from omnigent.runner.environment_filesystem import read_regular_file_beneath
from omnigent.windows_reparse import LinkComponentError, hold_directories

pytestmark = pytest.mark.skipif(os.name != "nt", reason="NTFS handles, junctions and share modes")


def _junction(link: Path, target: Path) -> None:
    import _winapi

    _winapi.CreateJunction(str(target), str(link))  # type: ignore[attr-defined]


def _symlink_or_skip(link: Path, target: Path) -> None:
    try:
        link.symlink_to(target, target_is_directory=target.is_dir())
    except OSError as exc:
        pytest.skip(f"symlinks need Developer Mode or elevation here: {exc}")


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    root = tmp_path / "workspace"
    (root / "src" / "pkg").mkdir(parents=True)
    (root / "src" / "main.py").write_bytes(b"print\n")
    (root / "src" / "pkg" / "mod.py").write_bytes(b"x = 1\n")
    return root


@pytest.fixture
def outside(tmp_path: Path) -> Path:
    root = tmp_path / "outside"
    root.mkdir()
    (root / "victim.txt").write_bytes(b"keep me")
    return root


def _delete(cwd: Path, raw_path: str, *, recursive: bool = False) -> dict[str, object]:
    policy = SandboxPolicy(
        backend_type="none",
        active=False,
        read_roots=None,
        write_roots=[],
        write_files=[],
        allow_network=True,
        cwd_allow_hidden=[],
    )
    return os_env._delete_impl(cwd, policy, raw_path, recursive=recursive)


def test_delete_impl_routes_to_the_windows_walker(workspace: Path) -> None:
    assert _delete(workspace, "src/main.py") == {
        "deleted": True,
        "type": "file",
        "bytes_deleted": 6,
    }
    assert not (workspace / "src" / "main.py").exists()


def test_read_only_file_is_deleted(workspace: Path) -> None:
    target = workspace / "src" / "main.py"
    target.chmod(stat.S_IREAD)

    assert _delete(workspace, "src/main.py")["type"] == "file"
    assert not target.exists()


def test_empty_directory_is_deleted_without_recursive(workspace: Path) -> None:
    (workspace / "empty").mkdir()

    assert _delete(workspace, "empty")["type"] == "directory"
    assert not (workspace / "empty").exists()


def test_non_empty_directory_needs_recursive(workspace: Path) -> None:
    result = _delete(workspace, "src")

    assert result["code"] == "directory_not_empty"
    assert (workspace / "src" / "pkg" / "mod.py").read_bytes() == b"x = 1\n"


def test_recursive_delete_removes_nested_links_without_following_them(
    workspace: Path, outside: Path
) -> None:
    (workspace / "src" / "pkg" / "mod.py").chmod(stat.S_IREAD)
    _junction(workspace / "src" / "pkg" / "escape", outside)

    result = _delete(workspace, "src", recursive=True)

    assert result == {"deleted": True, "type": "directory", "bytes_deleted": None}
    assert not (workspace / "src").exists()
    assert (outside / "victim.txt").read_bytes() == b"keep me"


def test_leaf_junction_removes_only_the_junction(workspace: Path, outside: Path) -> None:
    _junction(workspace / "link", outside)

    result = _delete(workspace, "link", recursive=True)

    assert result["type"] == "symlink"
    assert not os.path.lexists(workspace / "link")
    assert (outside / "victim.txt").read_bytes() == b"keep me"


@pytest.mark.parametrize("pointee", ["victim.txt", "."])
def test_leaf_symlink_removes_only_the_link(workspace: Path, outside: Path, pointee: str) -> None:
    _symlink_or_skip(workspace / "link", (outside / pointee).resolve())

    result = _delete(workspace, "link", recursive=True)

    assert result["type"] == "symlink"
    assert not os.path.lexists(workspace / "link")
    assert (outside / "victim.txt").read_bytes() == b"keep me"


def test_junction_swapped_into_a_parent_is_refused(workspace: Path, outside: Path) -> None:
    # The parent was resolved as a plain directory, then replaced by a junction.
    _junction(workspace / "swapped", outside)

    result = delete_beneath(workspace, ("swapped",), "victim.txt", recursive=False)

    assert result == {
        "error": "'swapped' became a link or junction during the delete",
        "code": "invalid_path",
    }
    assert (outside / "victim.txt").read_bytes() == b"keep me"


@pytest.mark.parametrize("raw_path", ["src/nope.py", "missing/nope.py", "src/main.py/inner"])
def test_missing_path_is_not_found(workspace: Path, raw_path: str) -> None:
    assert _delete(workspace, raw_path)["code"] == "not_found"


def test_held_directories_cannot_be_renamed_or_removed(workspace: Path) -> None:
    with hold_directories(workspace, ("src", "pkg"), follow_base=True) as held:
        assert held == workspace / "src" / "pkg"
        for path in (workspace / "src", held):
            with pytest.raises(PermissionError):
                path.rename(path.with_name("moved"))
        with pytest.raises(OSError):
            os.rmdir(held)
    (workspace / "src").rename(workspace / "moved")


def test_hold_directories_refuses_links_and_files(workspace: Path, outside: Path) -> None:
    _junction(workspace / "link", outside)

    with pytest.raises(LinkComponentError) as refused:
        with hold_directories(workspace, ("link",), follow_base=True):
            pass
    assert refused.value.component == "link"
    with pytest.raises(LinkComponentError):
        with hold_directories(workspace / "link", (), follow_base=False):
            pass
    with pytest.raises(NotADirectoryError) as not_directory:
        with hold_directories(workspace, ("src", "main.py"), follow_base=True):
            pass
    assert not_directory.value.errno == errno.ENOTDIR


def test_read_regular_file_beneath_reads_up_to_one_byte_past_the_cap(workspace: Path) -> None:
    assert read_regular_file_beneath(workspace, "src/pkg/mod.py", 100) == b"x = 1\n"
    assert read_regular_file_beneath(workspace, "src/pkg/mod.py", 2) == b"x ="


@pytest.mark.parametrize(
    "rel", ["link/victim.txt", "src/../src/main.py", "src\\main.py", "C:main.py", "src", "nope"]
)
def test_read_regular_file_beneath_refuses_unsafe_paths(
    workspace: Path, outside: Path, rel: str
) -> None:
    _junction(workspace / "link", outside)

    assert read_regular_file_beneath(workspace, rel, 100) is None


def test_read_regular_file_beneath_refuses_a_linked_root_or_leaf(
    workspace: Path, outside: Path
) -> None:
    _junction(workspace / "link", outside)
    _symlink_or_skip(workspace / "leaf", outside / "victim.txt")

    assert read_regular_file_beneath(workspace / "link", "victim.txt", 100) is None
    assert read_regular_file_beneath(workspace, "leaf", 100) is None
