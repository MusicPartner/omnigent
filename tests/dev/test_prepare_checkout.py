"""Unit tests for the checkout preparation helper (`just prepare-checkout`)."""

from __future__ import annotations

from pathlib import Path

from dev import prepare_checkout as pc


def test_pnpm_prefers_path() -> None:
    assert pc.pnpm_command(lambda n: f"/bin/{n}") == ["/bin/pnpm"]


def test_pnpm_falls_back_to_corepack() -> None:
    assert pc.pnpm_command(lambda n: "/bin/corepack" if n == "corepack" else None) == [
        "/bin/corepack",
        "pnpm",
    ]


def test_pnpm_missing() -> None:
    assert pc.pnpm_command(lambda n: None) is None


def test_venv_python_per_platform(tmp_path: Path) -> None:
    assert pc.venv_python(tmp_path, True) == tmp_path / ".venv" / "Scripts" / "python.exe"
    assert pc.venv_python(tmp_path, False) == tmp_path / ".venv" / "bin" / "python"


def test_git_config_changes() -> None:
    assert pc.git_config_changes({}) == [("core.autocrlf", "false"), ("core.longpaths", "true")]
    assert pc.git_config_changes({"core.autocrlf": "false", "core.longpaths": "TRUE"}) == []
    assert pc.git_config_changes({"core.autocrlf": "true", "core.longpaths": "true"}) == [
        ("core.autocrlf", "false")
    ]


def test_plan_recheckout() -> None:
    assert pc.plan_recheckout(False, False) == "none"
    assert pc.plan_recheckout(False, True) == "none"
    assert pc.plan_recheckout(True, True) == "skip-dirty"
    assert pc.plan_recheckout(True, False) == "recheckout"


def test_hooks_missing(tmp_path: Path) -> None:
    assert pc.hooks_missing(tmp_path) == ["pre-commit", "pre-push"]
    (tmp_path / "hooks").mkdir()
    (tmp_path / "hooks" / "pre-commit").write_text("x")
    assert pc.hooks_missing(tmp_path) == ["pre-push"]
