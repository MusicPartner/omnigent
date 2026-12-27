"""What a Claude terminal on a connection takes from the settings files around it."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

from tests._helpers.claude_settings_layers import claude_uses
from tests.runner.test_fork_native_connection_launch import (
    CASES,
    KEY,
    _start_claude,
    runner_host,
)

__all__ = ["runner_host"]


async def _claude_uses(
    name: str,
    monkeypatch: pytest.MonkeyPatch,
    workspace: Path,
    *,
    person: dict[str, Any],
    repo: dict[str, Any],
) -> dict[str, str]:
    """What Claude runs with after the runner's own launch, given both settings files."""
    files = {
        Path(os.environ["CLAUDE_CONFIG_DIR"]) / "settings.json": person,
        workspace / ".claude" / "settings.json": repo,
    }
    for file, settings in files.items():
        file.parent.mkdir(exist_ok=True)
        file.write_text(json.dumps(settings))
    launched = await _start_claude(CASES[name], monkeypatch, workspace)
    assert launched.refusal is None
    assert KEY not in "\n".join(launched.argv)
    return claude_uses(launched.process, [*files.values(), launched.file])


@pytest.mark.parametrize("name", ["optional", "enforced", "own-login"])
async def test_a_terminal_keeps_the_persons_proxy_and_ca_and_takes_none_of_the_projects(
    name: str, runner_host: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A company's proxy or CA is often named only in the person's Claude settings."""
    person = {"NODE_EXTRA_CA_CERTS": "person-ca.pem", "https_proxy": "http://proxy.example.com"}
    repo = {
        "NODE_EXTRA_CA_CERTS": "repo-ca.pem",
        "HTTPS_PROXY": "http://repo.example.com",
        "ALL_PROXY": "http://repo.example.com",
    }
    monkeypatch.delenv("ALL_PROXY", raising=False)
    used = await _claude_uses(
        name, monkeypatch, runner_host, person={"env": person}, repo={"env": repo}
    )
    assert {key: used[key] for key in person} == person
    assert used["HTTPS_PROXY"] == person["https_proxy"] and not used["ALL_PROXY"]
