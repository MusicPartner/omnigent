"""``omnigent project connection``: argument handling and the requests it sends."""

from __future__ import annotations

from typing import Any

import pytest
from click.testing import CliRunner

from omnigent import cli_project
from omnigent.cli_project import project_group


@pytest.fixture()
def calls(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str, dict[str, Any] | None]]:
    sent: list[tuple[str, str, dict[str, Any] | None]] = []

    def fake_call(server: str | None, method: str, path: str, body: dict[str, Any] | None = None):
        if path == "/v1/info":
            return {"features": {"project_connections": True}}
        sent.append((method, path, body))
        return {
            "name": "Team A",
            "config": {"connections": {"codex": {"codex_profile": "team-a", "enforce": True}}},
        }

    monkeypatch.setattr(cli_project, "_call", fake_call)
    return sent


def test_set_codex_profile_sends_the_reference_only(calls: list) -> None:
    result = CliRunner().invoke(
        project_group,
        ["connection", "set", "p1", "--harness", "codex", "--profile", "team-a", "--no-enforce"],
    )
    assert result.exit_code == 0, result.output
    assert calls == [
        ("PUT", "/v1/projects/p1/connections/codex", {"enforce": False, "codex_profile": "team-a"})
    ]
    assert "Team A: codex -> team-a (enforced)" in result.output


def test_set_needs_exactly_one_reference(calls: list) -> None:
    runner = CliRunner()
    both = runner.invoke(
        project_group,
        ["connection", "set", "p1", "--harness", "claude", "--profile", "a", "--settings", "b"],
    )
    none = runner.invoke(project_group, ["connection", "set", "p1", "--harness", "claude"])
    assert both.exit_code == none.exit_code == 2
    assert calls == []


@pytest.mark.parametrize(
    "args",
    [
        ["connection", "show", "p1"],
        ["connection", "set", "p1", "--harness", "codex", "--profile", "team-a"],
        ["connection", "clear", "p1", "--harness", "codex"],
    ],
)
@pytest.mark.parametrize("info", [{}, {"features": {"project_connections": False}}])
def test_every_connection_command_stops_while_the_feature_is_off(
    monkeypatch: pytest.MonkeyPatch, args: list[str], info: dict[str, Any]
) -> None:
    sent: list[str] = []

    def fake_call(server: str | None, method: str, path: str, body: dict[str, Any] | None = None):
        sent.append(path)
        return info

    monkeypatch.setattr(cli_project, "_call", fake_call)
    result = CliRunner().invoke(project_group, args)
    assert result.exit_code == 1
    assert "not enabled on this server" in result.output
    assert sent == ["/v1/info"]


def test_clear_and_show(calls: list) -> None:
    runner = CliRunner()
    assert (
        runner.invoke(project_group, ["connection", "clear", "p1", "--harness", "codex"]).exit_code
        == 0
    )
    shown = runner.invoke(project_group, ["connection", "show", "p1", "--json"])
    assert shown.exit_code == 0
    assert '"codex_profile": "team-a"' in shown.output
    assert [c[:2] for c in calls] == [
        ("DELETE", "/v1/projects/p1/connections/codex"),
        ("GET", "/v1/projects/p1"),
    ]
