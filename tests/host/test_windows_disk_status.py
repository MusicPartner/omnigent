"""The host disk-space probe reports a Windows drive root for paths under it."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from omnigent.host.disk_status import read_disk_volumes


def test_a_path_reports_its_filesystem_mount_point(tmp_path: Path) -> None:
    volumes = read_disk_volumes([tmp_path])

    assert len(volumes) == 1
    mount = Path(volumes[0].path)
    assert mount == tmp_path.resolve() or mount in tmp_path.resolve().parents
    assert 0 <= volumes[0].free_bytes <= volumes[0].total_bytes


@pytest.mark.skipif(sys.platform != "win32", reason="drive roots only exist on Windows")
def test_a_windows_path_reports_its_drive_root(tmp_path: Path) -> None:
    resolved = tmp_path.resolve()
    volumes = read_disk_volumes([tmp_path, resolved / "missing" / "child"])

    assert len(volumes) == 1
    assert volumes[0].path.rstrip("\\/") == resolved.drive


def test_paths_on_one_filesystem_are_reported_once(tmp_path: Path) -> None:
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()

    assert len(read_disk_volumes([tmp_path / "a", tmp_path / "b", tmp_path])) == 1
