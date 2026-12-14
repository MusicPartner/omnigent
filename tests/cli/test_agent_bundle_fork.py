"""Agent bundles uploaded from any client OS use '/' member names and stay inside the agent."""

from __future__ import annotations

import io
import sys
import tarfile
from pathlib import Path

import pytest
import yaml

from omnigent.cli import _bundle
from omnigent.errors import OmnigentError


def _link_directory(link: Path, target: Path) -> None:
    """Link *link* to *target*: a junction on Windows (no symlink right needed)."""
    if sys.platform == "win32":
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
    else:
        link.symlink_to(target, target_is_directory=True)


def _agent(tmp_path: Path) -> Path:
    agent = tmp_path / "agent"
    (agent / "tools" / "mcp").mkdir(parents=True)
    (agent / "skills" / "review").mkdir(parents=True)
    (agent / "config.yaml").write_text("spec_version: 1\nname: bundled\n", encoding="utf-8")
    (agent / "skills" / "review" / "SKILL.md").write_text("# Review\n", encoding="utf-8")
    (agent / "tools" / "mcp" / "templated.yaml").write_text(
        "name: templated\ntransport: http\nurl: http://localhost:9001/mcp\n"
        "headers:\n  Authorization: Bearer ${FORK_BUNDLE_TOKEN}\n",
        encoding="utf-8",
    )
    return agent


def test_bundle_members_use_forward_slashes_including_resolved_mcp_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FORK_BUNDLE_TOKEN", "tok-fork")

    with tarfile.open(fileobj=io.BytesIO(_bundle(_agent(tmp_path))), mode="r:gz") as archive:
        names = archive.getnames()
        templated = archive.extractfile("tools/mcp/templated.yaml")
        assert templated is not None
        resolved = yaml.safe_load(templated.read())

    assert sorted(names) == [
        "config.yaml",
        "skills/review/SKILL.md",
        "tools/mcp/templated.yaml",
    ]
    assert resolved["headers"] == {"Authorization": "Bearer tok-fork"}


def test_bundle_refuses_a_directory_link_that_leaves_the_agent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FORK_BUNDLE_TOKEN", "tok-fork")
    agent = _agent(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("not for upload\n", encoding="utf-8")
    _link_directory(agent / "skills" / "escape", outside)

    with pytest.raises(OmnigentError, match="outside"):
        _bundle(agent)
