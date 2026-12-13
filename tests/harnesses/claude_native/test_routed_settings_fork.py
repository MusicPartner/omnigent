"""A project-routed Claude launch merges its --settings files into Omnigent's settings."""

from __future__ import annotations

import contextvars
import json
from pathlib import Path

import pytest

from omnigent.harnesses.claude_native import bridge
from omnigent.harnesses.claude_native.routed_settings import mark_launch
from omnigent.project_connections import ProjectConnectionError


@pytest.fixture
def bridge_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(bridge, "_BRIDGE_ROOT", tmp_path)
    return tmp_path / "conv_routed"


def _settings_values(args: list[str]) -> list[str]:
    return [args[index + 1] for index, arg in enumerate(args) if arg == "--settings"]


def _project_settings(tmp_path: Path) -> Path:
    project = tmp_path / "project-settings.json"
    project.write_text(
        json.dumps({"env": {"ANTHROPIC_BASE_URL": "https://gateway.example.com"}, "model": "m"}),
        encoding="utf-8",
    )
    return project


def _in_fresh_context(function, *args, **kwargs):  # type: ignore[no-untyped-def]
    return contextvars.copy_context().run(function, *args, **kwargs)


def test_routed_launch_folds_the_settings_file_into_omnigents(
    tmp_path: Path, bridge_dir: Path
) -> None:
    project = _project_settings(tmp_path)

    def launch() -> list[str]:
        mark_launch(routed=True, settings_env={})
        return bridge.augment_claude_args(("--settings", str(project)), bridge_dir=bridge_dir)

    args = _in_fresh_context(launch)

    (ours,) = _settings_values(args)
    written = json.loads(Path(ours).read_text(encoding="utf-8"))
    assert written["env"]["ANTHROPIC_BASE_URL"] == "https://gateway.example.com"
    assert written["model"] == "m"
    assert "hooks" in written


def test_mark_covers_only_the_next_launch(tmp_path: Path, bridge_dir: Path) -> None:
    project = _project_settings(tmp_path)

    def launch_twice() -> list[str]:
        mark_launch(routed=True, settings_env={})
        bridge.augment_claude_args((), bridge_dir=bridge_dir)
        return bridge.augment_claude_args(("--settings", str(project)), bridge_dir=bridge_dir)

    args = _in_fresh_context(launch_twice)

    assert _settings_values(args)[0] == str(project)


def test_unrouted_launch_keeps_upstream_settings_handling(
    tmp_path: Path, bridge_dir: Path
) -> None:
    """An unreadable --settings file does not fail a launch no project routes."""
    missing = tmp_path / "missing.json"

    args = _in_fresh_context(
        bridge.augment_claude_args, ("--settings", str(missing)), bridge_dir=bridge_dir
    )

    values = _settings_values(args)
    assert values[0] == str(missing)
    assert len(values) == 2


def test_routed_launch_refuses_an_unreadable_settings_file(
    tmp_path: Path, bridge_dir: Path
) -> None:
    def launch() -> list[str]:
        mark_launch(routed=True, settings_env={})
        return bridge.augment_claude_args(
            ("--settings", str(tmp_path / "missing.json")), bridge_dir=bridge_dir
        )

    with pytest.raises(ProjectConnectionError):
        _in_fresh_context(launch)
