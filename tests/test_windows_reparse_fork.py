"""Junction and reparse-point detection in plugin and skill containment walks."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from omnigent.inner import pi_claude_plugins
from omnigent.windows_reparse import LinkComponentError, hold_beneath, is_link_or_reparse

pytestmark = pytest.mark.skipif(os.name != "nt", reason="NTFS junctions")


def _junction(link: Path, target: Path) -> None:
    # ``mklink /J`` needs neither administrator rights nor Developer Mode.
    subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(link), str(target)],
        check=True,
        capture_output=True,
    )


def test_junction_and_plain_entries(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    plain = tmp_path / "plain"
    plain.mkdir()
    link = tmp_path / "link"
    _junction(link, outside)
    assert link.is_junction()
    assert not link.is_symlink()
    assert is_link_or_reparse(link)
    assert not is_link_or_reparse(plain)
    with os.scandir(tmp_path) as scan:
        by_name = {entry.name: entry for entry in scan}
    assert is_link_or_reparse(by_name["link"])
    assert not is_link_or_reparse(by_name["plain"])


@pytest.mark.parametrize(
    ("parts", "error"),
    [
        ((), None),
        (("real", "inner"), None),
        (("link",), LinkComponentError),
        (("link", "inner"), LinkComponentError),
        (("real", "file"), NotADirectoryError),
        (("real", "missing"), FileNotFoundError),
        (("..", "outside"), OSError),
    ],
)
def test_a_directory_is_held_only_when_no_link_leads_to_it(
    tmp_path: Path, parts: tuple[str, ...], error: type[OSError] | None
) -> None:
    root = tmp_path / "root"
    (root / "real" / "inner").mkdir(parents=True)
    (root / "real" / "file").write_text("x", encoding="utf-8")
    (tmp_path / "outside" / "inner").mkdir(parents=True)
    _junction(root / "link", tmp_path / "outside")
    _junction(tmp_path / "base", root)
    if error is None:
        with hold_beneath(tmp_path / "base", parts) as held:
            assert os.path.samestat(os.fstat(held), root.joinpath(*parts).stat())
    else:
        with pytest.raises(error), hold_beneath(tmp_path / "base", parts):
            pass


def test_missing_entry_counts_as_link(tmp_path: Path) -> None:
    assert is_link_or_reparse(tmp_path / "missing")


def test_plugin_walk_does_not_follow_a_junction(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "SKILL.md").write_text("secret", encoding="utf-8")
    skills = tmp_path / "plugin" / "skills"
    (skills / "real").mkdir(parents=True)
    (skills / "real" / "SKILL.md").write_text("ok", encoding="utf-8")
    _junction(skills / "escape", outside)
    found = pi_claude_plugins._walk(skills, lambda name: name == "SKILL.md", 16)
    assert [relative for relative, _ in found] == [("real",)]


def test_junctioned_skills_root_is_skipped(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "x").mkdir()
    (outside / "x" / "SKILL.md").write_text("secret", encoding="utf-8")
    skills = tmp_path / "plugin" / "skills"
    skills.parent.mkdir()
    _junction(skills, outside)
    assert pi_claude_plugins._skill_dirs(skills, set()) == []
