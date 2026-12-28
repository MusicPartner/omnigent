"""Junction and reparse-point detection in plugin and skill containment walks."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from omnigent.inner import pi_claude_plugins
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


def test_plugin_walk_does_not_follow_a_junction(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "SKILL.md").write_text("secret", encoding="utf-8")
    skills = tmp_path / "plugin" / "skills"
    (skills / "real").mkdir(parents=True)
    (skills / "real" / "SKILL.md").write_text("ok", encoding="utf-8")
    link_directory(skills / "escape", outside)
    found = pi_claude_plugins._walk(skills, lambda name: name == "SKILL.md", 16)
    assert [relative for relative, _ in found] == [("real",)]


def test_junctioned_skills_root_is_skipped(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "x").mkdir()
    (outside / "x" / "SKILL.md").write_text("secret", encoding="utf-8")
    skills = tmp_path / "plugin" / "skills"
    skills.parent.mkdir()
    link_directory(skills, outside)
    assert pi_claude_plugins._skill_dirs(skills, set()) == []
