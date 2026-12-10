"""Windows: the Claude launch carries its env removals in the terminal spec, not an env wrapper."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from omnigent.harnesses.claude_native import main as claude_native
from omnigent.harnesses.claude_native import windows_env_unset


def test_split_env_wrapper_returns_names_program_and_args() -> None:
    assert windows_env_unset.split_env_wrapper(
        "env", ["-u", "A", "-u", "B", "claude", "-u", "--model", "x"]
    ) == (["A", "B"], "claude", ["-u", "--model", "x"])


@pytest.mark.parametrize(
    ("command", "args"),
    [("claude", ["--model", "x"]), ("env", ["claude"]), ("env", ["-u", "A"]), ("env", [])],
)
def test_split_env_wrapper_ignores_other_launches(command: str, args: list[str]) -> None:
    assert windows_env_unset.split_env_wrapper(command, args) is None


def _request(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, subscription: bool) -> dict:
    bridge_root = tmp_path / "claude-native"
    monkeypatch.setattr("omnigent.harnesses.claude_native.bridge._TRUSTED_PARENT", tmp_path)
    monkeypatch.setattr("omnigent.harnesses.claude_native.bridge._BRIDGE_ROOT", bridge_root)
    config = SimpleNamespace(
        env={},
        api_key_helper=None,
        model=None,
        routable_models=(),
        model_overrides={},
        subscription_auth=subscription,
    )
    return claude_native._claude_terminal_request(
        ("--print", "hi"),
        command="claude",
        bridge_dir=bridge_root / "session",
        claude_config=config if subscription else None,
    )


def _spec(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, subscription: bool) -> dict:
    return _request(tmp_path, monkeypatch, subscription=subscription)["spec"]


def test_windows_subscription_launch_runs_claude_and_unsets_through_the_spec(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(windows_env_unset, "IS_WINDOWS", True)

    spec = _spec(tmp_path, monkeypatch, subscription=True)

    assert spec["command"] == "claude"
    assert "env" not in spec["args"][:1]
    assert spec["args"][0] != "-u"
    assert set(spec["env_unset"]) >= {"ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"}
    assert claude_native._CLAUDE_CODE_NESTED_SESSION_ENV in spec["env_unset"]


def test_other_platforms_keep_the_env_wrapper(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(windows_env_unset, "IS_WINDOWS", False)

    spec = _spec(tmp_path, monkeypatch, subscription=True)

    assert spec["command"] == "env"
    assert "env_unset" not in spec


@pytest.mark.parametrize("windows", [True, False])
def test_settings_boundary_points_at_claudes_own_args(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, windows: bool
) -> None:
    """The runner splits the args at this index; it must follow the removed ``env`` prefix."""
    monkeypatch.setattr(windows_env_unset, "IS_WINDOWS", windows)
    plain = _request(tmp_path, monkeypatch, subscription=False)
    plain_args = plain["spec"]["args"][plain["claude_settings_args_start"] :]

    body = _request(tmp_path, monkeypatch, subscription=True)

    boundary = body["claude_settings_args_start"]
    assert 0 <= boundary <= len(body["spec"]["args"])
    assert body["spec"]["args"][boundary:] == plain_args
    assert (boundary == plain["claude_settings_args_start"]) is windows


def test_windows_launch_without_a_config_has_no_unset_list(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(windows_env_unset, "IS_WINDOWS", True)

    spec = _spec(tmp_path, monkeypatch, subscription=False)

    assert spec["command"] == "claude"
    assert "env_unset" not in spec
