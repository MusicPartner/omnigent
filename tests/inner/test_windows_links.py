"""Windows link fallbacks: junctions and hard links when symlinks are refused."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from omnigent.harnesses.antigravity_native import bridge
from omnigent.harnesses.kimi_native import credentials
from omnigent.inner import codex_executor, pi_mcp, pi_settings, windows_links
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
def test_kimi_session_home_links_dirs_and_files(
    no_symlinks: None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    user_home = tmp_path / "user-kimi"
    (user_home / "skills").mkdir(parents=True)
    (user_home / "credentials.json").write_text("{}", encoding="utf-8")
    for private in credentials._PRIVATE_ENTRIES:
        (user_home / private).write_text("private", encoding="utf-8")
    monkeypatch.setattr(credentials, "resolve_user_kimi_home", lambda: user_home)
    session_home = tmp_path / "session"

    credentials.build_kimi_session_home(session_home, bridge_dir=tmp_path / "bridge")

    assert (session_home / "skills").is_junction()
    assert os.path.samefile(session_home / "credentials.json", user_home / "credentials.json")
    for private in ("session_index.jsonl", "sessions"):
        assert not windows_links.is_link(session_home / private)


@pytest.mark.windows_only
def test_pi_resources_link_dir_and_file_and_replace_stale_junction(
    no_symlinks: None, tmp_path: Path
) -> None:
    old_global, new_global, managed = tmp_path / "old", tmp_path / "new", tmp_path / "managed"
    for root in (old_global, new_global):
        (root / "skills").mkdir(parents=True)
    (new_global / "mcp.json").write_text("{}", encoding="utf-8")
    managed.mkdir()

    pi_settings._symlink_agent_resources(managed, old_global)
    assert os.path.samefile(managed / "skills", old_global / "skills")
    pi_settings._symlink_agent_resources(managed, new_global)

    assert (managed / "skills").is_junction()
    assert os.path.samefile(managed / "skills", new_global / "skills")
    assert not os.path.samefile(managed / "skills", old_global / "skills")
    assert os.path.samefile(managed / "mcp.json", new_global / "mcp.json")


def test_pi_mcp_restore_user_link_hard_links_file(no_symlinks: None, tmp_path: Path) -> None:
    source, target, digest = tmp_path / "mcp.json", tmp_path / "managed.json", tmp_path / "digest"
    source.write_text("{}", encoding="utf-8")
    target.write_text("generated", encoding="utf-8")
    digest.write_text("hash", encoding="utf-8")

    pi_mcp._restore_user_link(target, source, digest)

    assert os.path.samefile(target, source)
    assert not digest.exists()


@pytest.mark.windows_only
def test_gemini_dir_becomes_junction(no_symlinks: None, tmp_path: Path) -> None:
    real, link = tmp_path / "gemini" / "skills", tmp_path / "bridge" / "skills"
    real.mkdir(parents=True)

    bridge._link_into_isolated_gemini_dir(real, link)

    assert link.is_junction()
    assert os.path.samefile(link, real)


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


def test_without_windows_flag_refused_symlink_still_raises(
    no_symlinks: None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(windows_links, "IS_WINDOWS", False)
    source, target = tmp_path / "mcp.json", tmp_path / "managed.json"
    source.write_text("{}", encoding="utf-8")

    with pytest.raises(OSError, match="privilege"):
        pi_mcp._restore_user_link(target, source, tmp_path / "digest")
    assert not target.exists()
