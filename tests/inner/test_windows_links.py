"""Windows link fallbacks: junctions and hard links when symlinks are refused."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from omnigent.inner import codex_executor, windows_links
from omnigent.runner.native import orchestration
from omnigent.spec.skill_sources import FRAMEWORK_SKILLS_DIR, framework_skill_names

_NO_PRIVILEGE = OSError(1314, "A required privilege is not held by the client")


@pytest.fixture
def no_symlinks(monkeypatch: pytest.MonkeyPatch) -> None:
    """Simulate a Windows machine whose user may not create symlinks."""

    def refuse(self: Path, *_args: object, **_kwargs: object) -> None:
        raise _NO_PRIVILEGE

    monkeypatch.setattr(Path, "symlink_to", refuse)
    monkeypatch.setattr(windows_links, "IS_WINDOWS", True)


@pytest.mark.windows_only
@pytest.mark.parametrize("relative", codex_executor._CODEX_HOME_SYMLINK_DIRS, ids=str)
def test_codex_home_dirs_become_junctions(
    no_symlinks: None, tmp_path: Path, relative: Path
) -> None:
    source, target = tmp_path / "source", tmp_path / "target"
    (source / relative).mkdir(parents=True)
    target.mkdir()

    codex_executor._populate_codex_home_config(target, source, minimal_config=False)

    assert (target / relative).is_junction()
    assert os.path.samefile(target / relative, source / relative)


@pytest.mark.windows_only
def test_orchestrator_skills_link_enabled_and_drop_disabled(
    no_symlinks: None, tmp_path: Path
) -> None:
    disabled = next(iter(framework_skill_names()))
    skills = tmp_path / "bundle" / "skills"
    skills.mkdir(parents=True)
    windows_links.link_entry(skills / disabled, FRAMEWORK_SKILLS_DIR / disabled)
    assert (skills / disabled).is_junction()

    orchestration._ensure_orchestrator_skills_in_bundle(
        tmp_path / "bundle", object(), workflows_enabled=False
    )

    package_skill = orchestration._OMNIGENT_PACKAGE_DIR / "onboarding/agent/skills/build-omnigent"
    assert (skills / "build-omnigent").is_junction()
    assert os.path.samefile(skills / "build-omnigent", package_skill)
    assert not (skills / disabled).exists()
    assert (FRAMEWORK_SKILLS_DIR / disabled).is_dir()
