"""The fork test plugin keeps the developer's real files out of tests."""

from __future__ import annotations

from pathlib import Path

import pytest

from omnigent import cli, config
from omnigent.host import identity
from omnigent.inner import codex_executor
from omnigent.onboarding import provider_config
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


def test_codex_sessions_do_not_copy_the_real_home_skills(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_dir = tmp_path / "real" / ".codex" / "skills"
    other_dir = tmp_path / "fake-home" / ".codex" / "skills"
    for skills_dir in (real_dir, other_dir):
        _write_skill(skills_dir)
    monkeypatch.setattr(markers, "_REAL_HOME_SKILL_DIRS", frozenset({real_dir.resolve()}))

    assert codex_executor.select_codex_skill_dirs("all", [real_dir]) == {}
    assert list(codex_executor.select_codex_skill_dirs("all", [other_dir])) == ["probe"]


def test_other_skill_dirs_are_still_discovered(tmp_path: Path) -> None:
    fake_home_dir = tmp_path / "fake-home" / ".agents" / "skills"
    _write_skill(fake_home_dir)

    assert [s.name for s in skill_sources._discover_skills(fake_home_dir, skipped=[])] == ["probe"]


@pytest.mark.windows_only
def test_the_home_a_test_sets_is_the_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    real_home = Path.home()
    monkeypatch.setenv("HOME", str(tmp_path))
    assert Path.home() == Path("~").expanduser() == tmp_path
    assert Path("~/.claude").expanduser() == tmp_path / ".claude"

    # USERPROFILE is the home on Windows, so a test that sets both gets that one.
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "profile"))
    assert Path.home() == tmp_path / "profile"

    monkeypatch.undo()
    assert Path.home() == real_home


def test_the_real_config_is_never_a_tests_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("OMNIGENT_CONFIG_HOME", raising=False)
    assert cli._effective_global_config_path() == markers._SCRATCH_CONFIG
    assert config.global_config_path() == identity.global_config_path() == markers._SCRATCH_CONFIG
    assert provider_config._config_path() == str(markers._SCRATCH_CONFIG)

    # A fake home set after omnigent was imported has its own config.
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    assert config.global_config_path() == tmp_path / ".omnigent" / "config.yaml"
    # A path a test chooses itself stays.
    chosen = tmp_path / "chosen" / "config.yaml"
    assert config.global_config_path(chosen) == chosen


@pytest.mark.windows_only
def test_starting_codex_leaves_no_key_in_the_real_credential_manager(tmp_path: Path) -> None:
    from omnigent.inner import codex_windows_mcp_login

    source, private = tmp_path / "codex", tmp_path / "private"
    (source / "secrets").mkdir(parents=True)
    (source / "secrets" / "mcp_oauth.age").write_bytes(b"encrypted")
    private.mkdir()

    codex_windows_mcp_login.share_mcp_login_store(private, source)

    assert isinstance(
        codex_windows_mcp_login._windows_credentials(), markers._EmptyCredentialManager
    )
    assert not codex_windows_mcp_login._record_path().exists()


@pytest.mark.parametrize("_run", [1, 2])
def test_no_test_sees_the_picker_agents_of_an_earlier_server(_run: int) -> None:
    from omnigent.server import fork_picker_agents

    assert fork_picker_agents._context is fork_picker_agents._app is None
    fork_picker_agents.use_app(object())
