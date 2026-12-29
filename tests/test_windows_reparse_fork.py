"""Junction and reparse-point detection."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from omnigent.windows_reparse import is_link_or_reparse
from tests._helpers.windows_reparse_points import link_directory

pytestmark = pytest.mark.skipif(os.name != "nt", reason="NTFS junctions")


def test_junction_and_plain_entries(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    plain = tmp_path / "plain"
    plain.mkdir()
    link = tmp_path / "link"
    link_directory(link, outside)
    assert link.is_junction()
    assert not link.is_symlink()
    assert is_link_or_reparse(link)
    assert not is_link_or_reparse(plain)
    with os.scandir(tmp_path) as scan:
        by_name = {entry.name: entry for entry in scan}
    assert is_link_or_reparse(by_name["link"])
    assert not is_link_or_reparse(by_name["plain"])


def test_missing_entry_counts_as_link(tmp_path: Path) -> None:
    assert is_link_or_reparse(tmp_path / "missing")
