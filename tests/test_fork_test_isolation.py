"""The fork test plugin keeps the developer's real skills out of discovery."""

from __future__ import annotations

from pathlib import Path

import pytest

from omnigent.spec import skill_sources
from tests import _fork_platform_markers as markers

_SKILL = "---\nname: probe\ndescription: probe skill\n---\nbody\n"


def _write_skill(skills_dir: Path) -> None:
    (skills_dir / "probe").mkdir(parents=True)
    (skills_dir / "probe" / "SKILL.md").write_text(_SKILL, encoding="utf-8")


def test_real_home_skill_dirs_are_not_discovered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_dir = tmp_path / "real" / ".agents" / "skills"
    _write_skill(real_dir)
    monkeypatch.setattr(markers, "_REAL_HOME_SKILL_DIRS", frozenset({real_dir.resolve()}))

    assert skill_sources._discover_skills(real_dir, skipped=[]) == []


def test_other_skill_dirs_are_still_discovered(tmp_path: Path) -> None:
    fake_home_dir = tmp_path / "fake-home" / ".agents" / "skills"
    _write_skill(fake_home_dir)

    assert [s.name for s in skill_sources._discover_skills(fake_home_dir, skipped=[])] == ["probe"]
