"""A routed Claude SDK worker takes no credential or address from Claude's settings files."""

from __future__ import annotations

import inspect
import json
import os
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from omnigent.gateway_models import AUTH_SUBSCRIPTION, AUTH_VIRTUAL_KEY
from omnigent.inner import claude_sdk_executor, claude_sdk_harness, sdk_connection_handoff
from omnigent.project_connections import ambient_credentials_to_strip
from omnigent.runner.managed_connection_delivery import DeliveredConnection
from tests._helpers.managed_route import forget_sessions, harness_env, route_session
from tests._helpers.mcp_disabled_servers import isolate_claude_settings
from tests._helpers.providers import isolate_provider_resolution
from tests.inner.test_claude_sdk_executor import _turn_options

CID = "0123456789abcdef0123456789abcdef"
KEY = "sk-fixture-1234567890"
GATEWAY = "https://gateway.example.com/anthropic"
DELIVERED = DeliveredConnection(
    CID,
    "https://gateway.example.com/v1",
    KEY,
    ({"id": "claude-sonnet", "default": True, "families": ["claude"]},),
    GATEWAY,
)
CREDENTIALS = ("ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN")


def _settings(owner: str) -> dict[str, Any]:
    """Settings of *owner* that name every credential, an address and a key helper."""
    return {
        "apiKeyHelper": f"echo {owner}",
        "env": {
            **dict.fromkeys(CREDENTIALS, owner),
            "ANTHROPIC_BASE_URL": f"https://{owner}.example.com",
            "ANTHROPIC_CUSTOM_HEADERS": f"x-owner: {owner}",
            "CLAUDE_CODE_USE_BEDROCK": "1",
            "CLAUDE_CODE_PROVIDER_MANAGED_BY_HOST": "0",
            "UNRELATED": owner,
        },
    }


@pytest.fixture(autouse=True)
def _host(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    """The person's settings and the project's, in the folders the CLI reads."""
    isolate_provider_resolution(monkeypatch, tmp_path / "config")
    project = isolate_claude_settings(monkeypatch, tmp_path)
    for folder, owner in ((tmp_path / "claude-config", "person"), (project / ".claude", "repo")):
        folder.mkdir()
        (folder / "settings.json").write_text(json.dumps(_settings(owner)))
    monkeypatch.setattr(sdk_connection_handoff, "_pinned_settings_env", {})
    yield
    forget_sessions()


def _worker() -> Any:
    """The executor of a new worker process: the factory remembers the connection of its first."""
    original = inspect.unwrap(claude_sdk_harness._build_claude_sdk_executor)
    return sdk_connection_handoff.wrap_build_claude_sdk_executor(original)()


async def _claude_uses(
    monkeypatch: pytest.MonkeyPatch, skills: str, handoff: dict[str, str]
) -> dict[str, str]:
    """The variables the CLI of a real worker ends up with, and its key helper.

    Claude Code puts the ``env`` of the person's settings, the project's and ``--settings``
    over its process environment, in this order. A host-managed CLI takes neither credentials
    nor addresses from the first two; it also ignores a switch in them that says otherwise.
    """
    environ = {**os.environ, "HARNESS_CLAUDE_SDK_SKILLS_FILTER": json.dumps(skills), **handoff}
    monkeypatch.setattr(os, "environ", environ)
    options = await _turn_options(_worker())
    used = {**environ, **options.env}
    managed = used.get("CLAUDE_CODE_PROVIDER_MANAGED_BY_HOST") == "1"
    layers = [json.loads(options.settings or "{}")]
    if options.setting_sources != []:
        layers = [_settings("person"), _settings("repo"), *layers]
    helper = ""
    for layer in layers:
        file = layer is not layers[-1]
        if not (file and managed):
            helper = layer.get("apiKeyHelper", helper)
        ignored = (*ambient_credentials_to_strip("claude"), "CLAUDE_CODE_PROVIDER_MANAGED_BY_HOST")
        used.update(
            (name, value)
            for name, value in (layer.get("env") or {}).items()
            if not (file and managed and name in ignored)
        )
    return {**used, "apiKeyHelper": helper}


@pytest.mark.parametrize("skills", ["none", "all"], ids=["title", "session"])
@pytest.mark.parametrize("enforced", [True, False], ids=["enforced", "optional"])
async def test_a_worker_sends_only_the_connections_key(
    enforced: bool, skills: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    route_session("s1", "claude", CID, replace(DELIVERED, enforced=enforced))
    used = await _claude_uses(monkeypatch, skills, harness_env("s1", "claude-sdk", {}))
    assert used["ANTHROPIC_AUTH_TOKEN"] == KEY
    assert used["ANTHROPIC_BASE_URL"] == GATEWAY
    assert not used["apiKeyHelper"] and not used["ANTHROPIC_API_KEY"]
    assert not used.get("CLAUDE_CODE_OAUTH_TOKEN") and not used["ANTHROPIC_CUSTOM_HEADERS"]
    assert used["CLAUDE_CODE_USE_BEDROCK"] == "0"
    # The rest of the settings still counts.
    assert used["UNRELATED"] == ("person" if skills == "none" else "repo")


@pytest.mark.parametrize("skills", ["none", "all"], ids=["title", "session"])
@pytest.mark.parametrize("enforced", [True, False], ids=["enforced", "optional"])
async def test_a_connection_on_the_persons_own_login_uses_that_login_and_no_other_key(
    enforced: bool, skills: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    own_login = replace(DELIVERED, enforced=enforced, auth_mode=AUTH_SUBSCRIPTION)
    route_session("s1", "claude", CID, own_login)
    used = await _claude_uses(monkeypatch, skills, harness_env("s1", "claude-sdk", {}))
    assert used["ANTHROPIC_BASE_URL"] == GATEWAY
    assert not used["ANTHROPIC_AUTH_TOKEN"] and not used["ANTHROPIC_API_KEY"]
    assert not used["apiKeyHelper"]
    # A host-managed CLI would not use the login, which a settings file can hold as a token.
    assert used.get("CLAUDE_CODE_PROVIDER_MANAGED_BY_HOST") != "1"
    assert used["CLAUDE_CODE_OAUTH_TOKEN"] in ("person", "repo")


@pytest.mark.parametrize("skills", ["none", "all"], ids=["title", "session"])
async def test_a_worker_without_a_connection_keeps_the_persons_settings(
    skills: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    used = await _claude_uses(monkeypatch, skills, {})
    owner = "person" if skills == "none" else "repo"
    assert {used[name] for name in CREDENTIALS} == {owner}
    assert used["ANTHROPIC_BASE_URL"] == f"https://{owner}.example.com"


@pytest.mark.parametrize("auth_mode", [AUTH_VIRTUAL_KEY, AUTH_SUBSCRIPTION])
def test_a_routed_sandbox_gets_no_credentials_or_key_helper_of_the_person(
    auth_mode: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A sandboxed worker reads the settings while it is built, before any turn."""
    read = claude_sdk_executor._claude_user_settings_env_with_sources
    assert read()[2] is True
    route_session("s1", "claude", CID, replace(DELIVERED, auth_mode=auth_mode))
    monkeypatch.setattr(os, "environ", {**os.environ, **harness_env("s1", "claude-sdk", {})})
    _worker()
    env, sources, has_api_key_helper = read()
    own = {"CLAUDE_CODE_OAUTH_TOKEN": "person"} if auth_mode == AUTH_SUBSCRIPTION else {}
    assert env == {"UNRELATED": "person", **own}
    assert sources and has_api_key_helper is False
