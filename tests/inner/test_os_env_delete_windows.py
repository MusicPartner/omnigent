"""Session-environment deletes and no-follow reads on Windows, which lacks ``dir_fd``."""

from __future__ import annotations

import errno
import os
import stat
from pathlib import Path

import pytest

from omnigent import windows_reparse
from omnigent.inner import os_env, windows_os_delete
from omnigent.inner.sandbox import SandboxPolicy
from omnigent.inner.windows_os_delete import delete_beneath
from omnigent.runner import windows_filesystem
from omnigent.runner.environment_filesystem import read_regular_file_beneath
from omnigent.windows_reparse import LinkComponentError, hold_directories
from tests._helpers.windows_reparse_points import (
    convert_after_hold,
    convert_to_junction,
    short_name,
    without_normalized_names,
)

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
    pkg = workspace / "src" / "pkg"
    with hold_directories(workspace, ("src", "pkg"), follow_base=True) as held:
        assert os.fstat(held).st_ino == os.stat(pkg).st_ino
        for path in (workspace / "src", pkg):
            with pytest.raises(PermissionError):
                path.rename(path.with_name("moved"))
        with pytest.raises(OSError):
            os.rmdir(pkg)
    (workspace / "src").rename(workspace / "moved")


def test_open_beneath_lists_and_classifies_through_handles(workspace: Path, outside: Path) -> None:
    _junction(workspace / "src" / "link", outside)

    with hold_directories(workspace, ("src",), follow_base=True) as src:
        listing = windows_reparse.open_beneath(
            src, "", windows_reparse.FILE_LIST_DIRECTORY, share=windows_reparse.SHARE_ALL
        )
        try:
            assert sorted(windows_reparse.list_directory(listing)) == ["link", "main.py", "pkg"]
        finally:
            os.close(listing)
        tags = {}
        for name in ("link", "main.py", "pkg"):
            fd = windows_reparse.open_beneath(src, name, windows_reparse.FILE_READ_ATTRIBUTES)
            tags[name] = windows_reparse.reparse_tag(fd)
            os.close(fd)
        # A name Windows would rewrite (trailing dot) is refused before the open.
        with pytest.raises(OSError) as refused:
            windows_reparse.open_beneath(src, "main.py.", windows_reparse.FILE_READ_ATTRIBUTES)
        assert refused.value.errno == errno.EINVAL

    assert tags == {"link": 0xA0000003, "main.py": 0, "pkg": 0}


@pytest.mark.parametrize(
    ("name", "plain"),
    [
        ("main.py", True),
        (".hidden", True),
        ("a b", True),
        ("main.py.", False),
        ("main.py ", False),
        ("...", False),
        ("..", False),
        ("", False),
        ("file:stream", False),
        ("a\\b", False),
        ("a/b", False),
    ],
)
def test_is_plain_name(name: str, plain: bool) -> None:
    assert windows_reparse.is_plain_name(name) is plain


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


def test_parent_converted_to_a_junction_after_the_check_does_not_redirect_a_delete(
    workspace: Path, outside: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (workspace / "a").mkdir()
    convert_after_hold(monkeypatch, windows_os_delete, workspace / "a", outside)

    result = _delete(workspace, "a/victim.txt")

    assert result["code"] == "invalid_path"
    assert "became a link or junction during the delete" in result["error"]
    assert (outside / "victim.txt").read_bytes() == b"keep me"


def test_parent_converted_to_a_junction_after_the_check_does_not_redirect_a_read(
    workspace: Path, outside: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (workspace / "a").mkdir()
    convert_after_hold(monkeypatch, windows_filesystem, workspace / "a", outside)

    assert read_regular_file_beneath(workspace, "a/victim.txt", 100) is None


def test_child_converted_to_a_junction_before_listing_does_not_empty_its_target(
    workspace: Path, outside: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    child = workspace / "t" / "e"
    child.mkdir(parents=True)
    child_id = os.stat(child).st_ino

    def convert_once(listed_id: int) -> None:
        if listed_id == child_id and not child.is_junction():
            convert_to_junction(child, outside)

    # The recursive walk has classified the child as a plain directory; convert it
    # just before the walk lists it, through a path or through its handle.
    real_listdir = os.listdir

    def listdir(path: str | Path) -> list[str]:
        if isinstance(path, str | Path):
            convert_once(os.stat(path, follow_symlinks=False).st_ino)
        return real_listdir(path)

    monkeypatch.setattr(windows_os_delete.os, "listdir", listdir)
    real_list_directory = getattr(windows_os_delete, "list_directory", None)
    if real_list_directory is not None:

        def list_directory(fd: int) -> list[str]:
            convert_once(os.fstat(fd).st_ino)
            return real_list_directory(fd)

        monkeypatch.setattr(windows_os_delete, "list_directory", list_directory)

    result = _delete(workspace, "t", recursive=True)

    assert child.is_junction() or not os.path.lexists(child)
    assert (outside / "victim.txt").read_bytes() == b"keep me"
    assert result["deleted"] is True


@pytest.mark.parametrize("raw_path", ["src/main.py.", "src/main.py ", "src/...", "src/main.py:x"])
def test_names_windows_would_normalise_are_refused(workspace: Path, raw_path: str) -> None:
    result = _delete(workspace, raw_path, recursive=True)

    assert result["code"] == "invalid_path"
    assert (workspace / "src" / "main.py").read_bytes() == b"print\n"


@pytest.mark.parametrize("rel", ["src/main.py.", "src/main.py ", "src./main.py", "src /main.py"])
def test_reads_refuse_names_windows_would_normalise(workspace: Path, rel: str) -> None:
    assert read_regular_file_beneath(workspace, rel, 100) is None


_EMOJI = "\U0001f600"  # one code point, two UTF-16 units


def test_names_are_measured_in_utf16_units(workspace: Path) -> None:
    (workspace / _EMOJI).write_bytes(b"short")
    (workspace / f"{_EMOJI}x").write_bytes(b"long")

    assert read_regular_file_beneath(workspace, f"{_EMOJI}x", 100) == b"long"
    assert _delete(workspace, f"{_EMOJI}x")["type"] == "file"
    assert (workspace / _EMOJI).read_bytes() == b"short"
    assert _delete(workspace, _EMOJI)["type"] == "file"
    assert list(workspace.glob(f"{_EMOJI}*")) == []


def test_a_name_past_the_component_limit_does_not_wrap_to_a_shorter_one(workspace: Path) -> None:
    (workspace / "k").write_bytes(b"k")
    name = "k" + "x" * 32768

    # Upstream maps ENAMETOOLONG to delete_failed.
    assert _delete(workspace, name)["code"] == "delete_failed"
    assert read_regular_file_beneath(workspace, name, 100) is None
    assert (workspace / "k").read_bytes() == b"k"


@pytest.mark.parametrize(
    ("name", "plain"),
    [("x" * 255, True), ("x" * 256, False), (_EMOJI * 127, True), (_EMOJI * 128, False)],
)
def test_open_beneath_limits_names_to_255_utf16_units(
    workspace: Path, name: str, plain: bool
) -> None:
    with hold_directories(workspace, (), follow_base=True) as root:
        with pytest.raises(OSError) as raised:
            windows_reparse.open_beneath(root, name, windows_reparse.FILE_READ_ATTRIBUTES)
    expected = errno.ENOENT if plain else errno.ENAMETOOLONG
    assert raised.value.errno == expected


def test_a_name_past_the_limit_is_refused_before_any_open_on_delete(workspace: Path) -> None:
    assert _delete(workspace, "src/" + "x" * 256)["code"] == "delete_failed"
    assert _delete(workspace, "x" * 256 + "/main.py")["code"] == "delete_failed"


def test_recursive_delete_removes_a_name_that_is_not_valid_utf16(workspace: Path) -> None:
    (workspace / "t").mkdir()
    (workspace / "t" / "bad\ud800").write_bytes(b"x")

    assert _delete(workspace, "t", recursive=True)["type"] == "directory"
    assert not (workspace / "t").exists()


def test_short_names_are_refused(workspace: Path) -> None:
    long_file = workspace / "longfilename.txt"
    long_file.write_bytes(b"long")
    long_dir = workspace / "longdirectoryname"
    long_dir.mkdir()
    (long_dir / "f.txt").write_bytes(b"f")
    short_file, short_dir = short_name(long_file), short_name(long_dir)
    if short_file.lower() == long_file.name:
        pytest.skip("8.3 short names are disabled on this volume")

    assert _delete(workspace, short_file)["code"] == "invalid_path"
    refused = delete_beneath(workspace, (short_dir,), "f.txt", recursive=False)
    assert refused["code"] == "invalid_path"
    assert read_regular_file_beneath(workspace, short_file, 100) is None
    assert read_regular_file_beneath(workspace, f"{short_dir}/f.txt", 100) is None
    assert long_file.read_bytes() == b"long"
    assert (long_dir / "f.txt").read_bytes() == b"f"


def test_names_are_matched_without_regard_to_case(workspace: Path) -> None:
    assert read_regular_file_beneath(workspace, "SRC/MAIN.PY", 100) == b"print\n"
    assert _delete(workspace, "src/MAIN.PY")["type"] == "file"
    assert not (workspace / "src" / "main.py").exists()


@pytest.mark.parametrize("name", ["a*b", "a?b", 'a"b', "a<b", "a>b", "a|b"])
def test_names_windows_cannot_store_are_not_found(workspace: Path, name: str) -> None:
    assert _delete(workspace, f"src/{name}")["code"] == "not_found"
    assert read_regular_file_beneath(workspace, f"src/{name}", 100) is None


def test_open_beneath_closes_the_handle_when_wrapping_it_fails(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import msvcrt

    def refuse(handle: int, flags: int) -> int:
        raise OSError(errno.EMFILE, "Too many open files")

    access = windows_reparse.DELETE | windows_reparse.FILE_READ_ATTRIBUTES
    with hold_directories(workspace, ("src",), follow_base=True) as src:
        with monkeypatch.context() as patched:
            patched.setattr(msvcrt, "open_osfhandle", refuse)
            with pytest.raises(OSError):
                windows_reparse.open_beneath(src, "main.py", access)
        # A leaked handle without delete sharing would refuse this.
        (workspace / "src" / "main.py").unlink()


def test_without_normalized_names_plain_names_are_checked_against_the_listing(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    without_normalized_names(monkeypatch)

    assert read_regular_file_beneath(workspace, "SRC/PKG/MOD.PY", 100) == b"x = 1\n"
    assert _delete(workspace, "src/main.py")["type"] == "file"
    assert _delete(workspace, "src", recursive=True)["type"] == "directory"
    assert not (workspace / "src").exists()


def test_without_normalized_names_short_names_are_refused(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    long_file = workspace / "longfilename.txt"
    long_file.write_bytes(b"long")
    short_file = short_name(long_file)
    if short_file.lower() == long_file.name:
        pytest.skip("8.3 short names are disabled on this volume")
    without_normalized_names(monkeypatch)

    assert _delete(workspace, short_file)["code"] == "invalid_path"
    assert read_regular_file_beneath(workspace, short_file, 100) is None
    assert long_file.read_bytes() == b"long"


@pytest.mark.parametrize("replaced", [True, False], ids=["another-entry-takes-the-name", "gone"])
def test_without_normalized_names_a_rename_between_open_and_check_is_refused(
    workspace: Path, monkeypatch: pytest.MonkeyPatch, replaced: bool
) -> None:
    entry = workspace / "src" / "main.py"

    def rename_away() -> None:
        entry.rename(workspace / "src" / "moved.py")
        if replaced:
            entry.write_bytes(b"other")

    with hold_directories(workspace, ("src",), follow_base=True) as src:
        without_normalized_names(monkeypatch, rename_away)
        # Delete sharing lets the entry be renamed while the open handle exists.
        with pytest.raises(windows_reparse.AliasedNameError) as raised:
            windows_reparse.open_beneath(
                src,
                "main.py",
                windows_reparse.FILE_READ_ATTRIBUTES,
                share=windows_reparse.SHARE_ALL,
            )
    assert raised.value.stored is None


def test_without_normalized_names_or_file_ids_the_open_fails_closed(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    without_normalized_names(monkeypatch)
    monkeypatch.setattr(windows_reparse, "_file_id", lambda fd: 0)

    assert _delete(workspace, "src/main.py")["code"] == "delete_failed"
    assert (workspace / "src" / "main.py").exists()


def test_other_name_query_failures_are_not_masked_by_the_listing(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def denied(fd: int) -> str:
        raise OSError(None, "Access is denied.", None, 5)

    monkeypatch.setattr(windows_reparse, "_stored_name", denied)
    monkeypatch.setattr(windows_reparse, "_listed_name", pytest.fail)

    assert read_regular_file_beneath(workspace, "src/main.py", 100) is None
