"""Fork checks for the Claude plugin bridge on Windows: linked files and commands."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from omnigent.inner import pi_claude_plugins as module
from tests.inner.test_pi_claude_plugins import (  # noqa: F401
    _install,
    _skill,
    claude_dir,
)

_WINDOWS_PRIVILEGE_NOT_HELD = 1314


def _symlink_or_skip(link: Path, target: Path) -> None:
    try:
        link.symlink_to(target)
    except OSError as exc:
        if getattr(exc, "winerror", None) == _WINDOWS_PRIVILEGE_NOT_HELD:
            pytest.skip("creating symlinks needs Developer Mode or elevation")
        raise


def test_reader_refuses_a_symlinked_resource_file(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """A linked plugin file is never read, even where O_NOFOLLOW does not exist."""
    target = tmp_path / "outside.json"
    target.write_text('{"pi": {}}', encoding="utf-8")
    link = tmp_path / "package.json"
    _symlink_or_skip(link, target)

    with caplog.at_level(logging.WARNING, logger=module.__name__):
        assert module._read_bytes(link, 1024) is None

    assert str(link) in caplog.text
    assert module._read_bytes(target, 1024) == b'{"pi": {}}'
    assert module._read_bytes(link, 1024, follow_symlinks=True) == b'{"pi": {}}'
    assert module._read_bytes(tmp_path / "missing.json", 1024) is None


@pytest.mark.windows_only
def test_a_plugin_on_windows_brings_its_skills_but_no_commands(
    claude_dir: Path,  # noqa: F811
    tmp_path: Path,
) -> None:
    """``plugin:command`` is not a legal file name on Windows, and Pi names commands by file."""
    root = _install(
        claude_dir, "dp@market", files={**_skill("review"), "commands/go.md": "Go $ARGUMENTS\n"}
    )

    settings = module.add_claude_plugin_resources({}, tmp_path / "managed")

    assert settings == {"skills": [str(root / "skills" / "review")]}
