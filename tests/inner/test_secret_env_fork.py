"""Credential names in a child environment follow Windows' case-insensitive lookup."""

from __future__ import annotations

import pytest
from mcp import StdioServerParameters
from mcp.client import stdio as mcp_stdio

from omnigent.inner import secret_env
from omnigent.inner.secret_env import (
    drop_other_spellings,
    last_spelling_wins,
    remove_env_names,
    remove_env_prefix,
    set_env_values,
)
from omnigent.inner.terminal import terminal_pane_environment
from omnigent.tools import mcp as mcp_tools


def test_removal_takes_every_spelling_on_windows_and_only_the_exact_name_elsewhere() -> None:
    env = {"ANTHROPIC_API_KEY": "a", "Anthropic_Api_Key": "b", "PATH": "/bin"}
    remove_env_names(env, ["ANTHROPIC_API_KEY"], windows=True)
    assert env == {"PATH": "/bin"}

    env = {"ANTHROPIC_API_KEY": "a", "Anthropic_Api_Key": "b"}
    remove_env_names(env, ["ANTHROPIC_API_KEY"], windows=False)
    assert env == {"Anthropic_Api_Key": "b"}


def test_prefix_removal_matches_any_letter_case_on_windows() -> None:
    env = {"COPILOT_PROVIDER_TYPE": "x", "copilot_provider_api_key": "y", "COPILOT_MODEL": "m"}
    remove_env_prefix(env, "COPILOT_PROVIDER_", windows=True)
    assert env == {"COPILOT_MODEL": "m"}


def test_setting_a_value_replaces_its_other_spellings() -> None:
    env = {"Omnigent_Managed_Connection_Key": "ambient"}
    set_env_values(env, {"OMNIGENT_MANAGED_CONNECTION_KEY": "delivered"}, windows=True)
    assert env == {"OMNIGENT_MANAGED_CONNECTION_KEY": "delivered"}


def test_the_named_spelling_survives_and_its_variants_go() -> None:
    env = {"anthropic_auth_token": "ambient", "ANTHROPIC_AUTH_TOKEN": "delivered", "PATH": "/bin"}
    drop_other_spellings(env, ["ANTHROPIC_AUTH_TOKEN", "MISSING"], windows=True)
    assert env == {"ANTHROPIC_AUTH_TOKEN": "delivered", "PATH": "/bin"}


def test_the_overlay_spelling_wins_a_merged_environment() -> None:
    merged = {"GITHUB_TOKEN": "ambient", "PATH": "/bin"} | {"github_token": "spec"}
    assert last_spelling_wins(merged, windows=True) == {"PATH": "/bin", "github_token": "spec"}
    assert last_spelling_wins(merged, windows=False) == merged


def test_a_pane_unsets_and_overrides_every_spelling_on_windows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(secret_env, "IS_WINDOWS", True)
    monkeypatch.setenv("OMNIGENT_TEST_AMBIENT", "kept")
    env = terminal_pane_environment(
        inherit_env=True,
        env={
            "openai_api_key": "configured",
            "ANTHROPIC_AUTH_TOKEN": "delivered",
            "anthropic_auth_token": "configured",
        },
        env_unset=["OPENAI_API_KEY"],
    )
    assert not [key for key in env if key.upper() == "OPENAI_API_KEY"]
    assert [key for key in env if key.upper() == "ANTHROPIC_AUTH_TOKEN"] == [
        "ANTHROPIC_AUTH_TOKEN"
    ]
    assert env["ANTHROPIC_AUTH_TOKEN"] == "delivered"
    assert env["OMNIGENT_TEST_AMBIENT"] == "kept"


def test_a_stdio_mcp_server_gets_the_spec_spelling_on_windows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[StdioServerParameters] = []
    wrapped = secret_env.wrap_stdio_client(lambda server: seen.append(server))
    params = StdioServerParameters(
        command="server", env={"GITHUB_TOKEN": "ambient", "github_token": "spec"}
    )

    monkeypatch.setattr(secret_env, "IS_WINDOWS", False)
    wrapped(params)
    monkeypatch.setattr(secret_env, "IS_WINDOWS", True)
    wrapped(params)

    assert seen[0].env == {"GITHUB_TOKEN": "ambient", "github_token": "spec"}
    assert seen[1].env == {"github_token": "spec"}


async def test_the_mcp_client_starts_its_stdio_server_with_one_spelling(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    started: list[dict[str, str]] = []

    async def spawn(*, env: dict[str, str], **_: object) -> None:
        started.append(env)
        raise OSError("not started in this test")

    monkeypatch.setattr(secret_env, "IS_WINDOWS", True)
    monkeypatch.setattr(mcp_stdio, "_create_platform_compatible_process", spawn)
    params = StdioServerParameters(
        command="server", env={"EXAMPLE_TOKEN": "ambient", "example_token": "spec"}
    )

    with pytest.raises(OSError, match="not started"):
        async with mcp_tools.stdio_client(params):
            pass

    [env] = started
    assert {name: env[name] for name in env if name.upper() == "EXAMPLE_TOKEN"} == {
        "example_token": "spec"
    }
