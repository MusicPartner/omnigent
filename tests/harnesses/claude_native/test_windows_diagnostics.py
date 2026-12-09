"""Windows Claude debug-log capture: owner-only, link-safe file operations."""

from __future__ import annotations

import logging
import os
import subprocess
from pathlib import Path

import pytest

from omnigent.harnesses.claude_native import bridge, diagnostics
from omnigent.process_logging import HARNESS_STDERR_ENABLED_ENV_VAR

pytestmark = pytest.mark.skipif(os.name != "nt", reason="NTFS reparse points and ACLs")


def _make_junction(link: Path, target: Path) -> None:
    subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(link), str(target)],
        check=True,
        capture_output=True,
    )


@pytest.fixture
def capture_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An owner-only bridge directory with capture enabled."""
    from omnigent.harnesses.claude_native import windows_diagnostics

    monkeypatch.setattr(bridge, "_TRUSTED_PARENT", tmp_path)
    monkeypatch.setattr(bridge, "_BRIDGE_ROOT", tmp_path)
    monkeypatch.setenv(HARNESS_STDERR_ENABLED_ENV_VAR, "true")
    directory = tmp_path / "bridge"
    directory.mkdir()
    windows_diagnostics.prepare_directory(directory)
    return directory


def test_open_directory_accepts_owner_only_directory(capture_dir: Path) -> None:
    from omnigent.harnesses.claude_native import windows_diagnostics

    assert windows_diagnostics.open_directory(capture_dir) == capture_dir


def test_open_directory_refuses_junction(capture_dir: Path, tmp_path: Path) -> None:
    from omnigent.harnesses.claude_native import windows_diagnostics

    link = tmp_path / "linked"
    _make_junction(link, capture_dir)

    with pytest.raises(OSError, match="reparse"):
        windows_diagnostics.open_directory(link)
    with pytest.raises(OSError, match="reparse"):
        windows_diagnostics.prepare_directory(link)


def test_open_directory_refuses_regular_file(tmp_path: Path) -> None:
    from omnigent.harnesses.claude_native import windows_diagnostics

    (tmp_path / "file").write_text("x")

    with pytest.raises(OSError, match="not a directory"):
        windows_diagnostics.open_directory(tmp_path / "file")


def test_open_file_reads_plain_file_and_reports_missing(capture_dir: Path) -> None:
    from omnigent.harnesses.claude_native import windows_diagnostics

    (capture_dir / "log").write_bytes(b"hello")
    fd = windows_diagnostics.open_file(capture_dir, "log")
    try:
        assert os.read(fd, 16) == b"hello"
    finally:
        os.close(fd)
    with pytest.raises(FileNotFoundError):
        windows_diagnostics.open_file(capture_dir, "missing")


def test_open_file_refuses_hard_linked_file(capture_dir: Path, tmp_path: Path) -> None:
    from omnigent.harnesses.claude_native import windows_diagnostics

    original = tmp_path / "original"
    original.write_text("secret")
    os.link(original, capture_dir / "log")

    with pytest.raises(OSError, match="regular file"):
        windows_diagnostics.open_file(capture_dir, "log")


def test_open_file_refuses_junction_entry(capture_dir: Path, tmp_path: Path) -> None:
    from omnigent.harnesses.claude_native import windows_diagnostics

    target = tmp_path / "outside"
    target.mkdir()
    _make_junction(capture_dir / "log", target)

    with pytest.raises(OSError):
        windows_diagnostics.open_file(capture_dir, "log")


def test_open_file_allows_rename_while_open(capture_dir: Path) -> None:
    """Claude rotates its log by renaming it while the follower still holds it."""
    from omnigent.harnesses.claude_native import windows_diagnostics

    (capture_dir / "log").write_text("a")
    fd = windows_diagnostics.open_file(capture_dir, "log")
    try:
        os.replace(capture_dir / "log", capture_dir / "log.1")
        assert os.read(fd, 4) == b"a"
    finally:
        os.close(fd)


def test_create_file_is_exclusive_and_never_follows_a_junction(
    capture_dir: Path, tmp_path: Path
) -> None:
    from omnigent.harnesses.claude_native import windows_diagnostics

    os.close(windows_diagnostics.create_file(capture_dir, "log"))
    assert (capture_dir / "log").stat().st_size == 0
    with pytest.raises(OSError):
        windows_diagnostics.create_file(capture_dir, "log")

    target = tmp_path / "outside"
    target.mkdir()
    _make_junction(capture_dir / "trap", target)
    with pytest.raises(OSError):
        windows_diagnostics.create_file(capture_dir, "trap")
    assert list(target.iterdir()) == []


def test_stat_and_unlink_entry_do_not_follow_junctions(capture_dir: Path, tmp_path: Path) -> None:
    from omnigent.harnesses.claude_native import windows_diagnostics

    target = tmp_path / "outside"
    target.mkdir()
    (target / "keep").write_text("x")
    _make_junction(capture_dir / "trap", target)

    assert windows_diagnostics.stat_entry(capture_dir, "trap").st_file_attributes & 0x400
    with pytest.raises(FileNotFoundError):
        windows_diagnostics.stat_entry(capture_dir, "absent")
    windows_diagnostics.unlink_entry(capture_dir, "trap")
    assert not (capture_dir / "trap").exists()
    assert (target / "keep").exists()


def test_proxy_os_routes_calls_on_a_path_handle(capture_dir: Path) -> None:
    from omnigent.harnesses.claude_native import windows_diagnostics

    proxy = windows_diagnostics.proxy_os(os)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | proxy.O_NOFOLLOW
    proxy.close(proxy.open("log", flags, 0o600, dir_fd=capture_dir))
    proxy.close(capture_dir)

    assert proxy.stat("log", dir_fd=capture_dir, follow_symlinks=False).st_size == 0
    reader = proxy.open("log", os.O_RDONLY | proxy.O_NONBLOCK, dir_fd=capture_dir)
    proxy.close(reader)
    proxy.unlink("log", dir_fd=capture_dir)
    assert not (capture_dir / "log").exists()
    assert proxy.O_DIRECTORY == 0
    assert proxy.getpid() == os.getpid()


def test_augment_creates_owned_capture_and_follower_reads_it(
    capture_dir: Path, caplog: pytest.LogCaptureFixture
) -> None:
    args = diagnostics.augment_claude_debug_args(["--model", "x"], capture_dir)

    debug_file = Path(args[args.index("--debug-file") + 1])
    assert debug_file.parent == capture_dir
    assert (capture_dir / diagnostics.CLAUDE_DEBUG_LOG_MARKER).exists()

    debug_file.write_bytes(b"first line\nsecond line\n")
    follower = diagnostics.ClaudeDebugLogFollower(capture_dir)
    with caplog.at_level(logging.INFO, logger=diagnostics.__name__):
        follower.poll("session")
    follower.close("session")

    assert "first line" in caplog.text
    assert follower.health_snapshot()["diagnostic_capture_state"] == "ready"


def test_augment_replaces_previous_capture(capture_dir: Path) -> None:
    first = diagnostics.augment_claude_debug_args([], capture_dir)
    second = diagnostics.augment_claude_debug_args([], capture_dir)

    assert not Path(first[first.index("--debug-file") + 1]).exists()
    assert Path(second[second.index("--debug-file") + 1]).exists()


def test_augment_refuses_junction_bridge_dir(capture_dir: Path, tmp_path: Path) -> None:
    link = tmp_path / "linked-bridge"
    _make_junction(link, capture_dir)

    assert diagnostics.augment_claude_debug_args(["--model", "x"], link) == ["--model", "x"]
    assert list(capture_dir.iterdir()) == []


def test_follower_reports_read_error_for_junction_bridge_dir(
    capture_dir: Path, tmp_path: Path
) -> None:
    link = tmp_path / "linked-bridge"
    _make_junction(link, capture_dir)
    follower = diagnostics.ClaudeDebugLogFollower(link)

    follower.poll("session")

    assert follower.health_snapshot()["diagnostic_capture_state"] == "read_error"
