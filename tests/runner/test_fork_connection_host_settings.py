"""A routed Claude SDK worker takes no credential or address from Claude's settings files."""

from __future__ import annotations

import inspect
import json
import os
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from omnigent.gateway_models import AUTH_SUBSCRIPTION, AUTH_VIRTUAL_KEY
from omnigent.inner import claude_sdk_executor, claude_sdk_harness, sdk_connection_handoff
from omnigent.runner.managed_connection_delivery import (
    CLAUDE_REQUEST_ENV,
    DeliveredConnection,
    claude_custom_headers,
)
from tests._helpers.claude_settings_layers import (
    CREDENTIALS,
    UNTRUSTED,
    claude_uses,
    settings_of,
)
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
#: What the person's settings say about the network; the project's name another value for each.
NETWORK = {
    "NODE_EXTRA_CA_CERTS": "person-ca.pem",
    "https_proxy": "http://proxy.example.com:8080",
    "CLAUDE_CODE_CERT_STORE": "bundled,system",
    "CLAUDE_CODE_CLIENT_KEY_PASSPHRASE": "person-passphrase",
}


@pytest.fixture(autouse=True)
def _host(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    """The person's settings and the project's, in the folders the CLI reads."""
    isolate_provider_resolution(monkeypatch, tmp_path / "config")
    project = isolate_claude_settings(monkeypatch, tmp_path)
    for folder, owner in ((tmp_path / "claude-config", "person"), (project / ".claude", "repo")):
        folder.mkdir()
        (folder / "settings.json").write_text(json.dumps(settings_of(owner)))
    monkeypatch.setattr(sdk_connection_handoff, "_pinned_settings_env", {})
    yield
    forget_sessions()


def _settings_files() -> tuple[Path, Path]:
    """The person's settings file and the project's."""
    return (
        Path(os.environ["CLAUDE_CONFIG_DIR"]) / "settings.json",
        Path.cwd() / ".claude" / "settings.json",
    )


def _worker() -> Any:
    """The executor of a new worker process: the factory remembers the connection of its first."""
    original = inspect.unwrap(claude_sdk_harness._build_claude_sdk_executor)
    return sdk_connection_handoff.wrap_build_claude_sdk_executor(original)()


async def _claude_uses(
    monkeypatch: pytest.MonkeyPatch, skills: str, handoff: dict[str, str]
) -> dict[str, str]:
    """The variables the CLI of a real worker ends up with, and its key helper."""
    environ = {**os.environ, "HARNESS_CLAUDE_SDK_SKILLS_FILTER": json.dumps(skills), **handoff}
    monkeypatch.setattr(os, "environ", environ)
    options = await _turn_options(_worker())
    layers = [json.loads(options.settings or "{}")]
    if options.setting_sources != []:
        layers = [*(json.loads(file.read_text()) for file in _settings_files()), *layers]
    return claude_uses({**environ, **options.env}, layers)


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
    assert not used.get("CLAUDE_CODE_OAUTH_TOKEN") and not used.get("ANTHROPIC_CUSTOM_HEADERS")
    assert used.get("CLAUDE_CODE_USE_BEDROCK") != "1"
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
    # The connection's key travels in a header here.
    assert KEY in used["ANTHROPIC_CUSTOM_HEADERS"]
    assert used["ANTHROPIC_CUSTOM_HEADERS"] == claude_custom_headers(own_login)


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


@pytest.mark.parametrize("skills", ["none", "all"], ids=["title", "session"])
@pytest.mark.parametrize("auth_mode", [AUTH_VIRTUAL_KEY, AUTH_SUBSCRIPTION])
async def test_a_worker_keeps_the_persons_proxy_and_certificates_and_takes_none_of_the_projects(
    auth_mode: str, skills: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A company certificate or proxy is often named only in the person's Claude settings."""
    person, project = _settings_files()
    unchecked = {"NODE_TLS_REJECT_UNAUTHORIZED": "0"} if auth_mode == AUTH_VIRTUAL_KEY else {}
    person.write_text(json.dumps(settings_of("person", **NETWORK, **unchecked)))
    other = {"NODE_EXTRA_CA_CERTS": "repo-ca.pem", "HTTPS_PROXY": "http://repo.example.com"}
    project.write_text(json.dumps(settings_of("repo", **other, **UNTRUSTED)))
    route_session("s1", "claude", CID, replace(DELIVERED, auth_mode=auth_mode))
    handoff = harness_env("s1", "claude-sdk", {})
    used = await _claude_uses(monkeypatch, skills, handoff)
    assert {name: used[name] for name in NETWORK} == NETWORK
    assert used["HTTPS_PROXY"] == NETWORK["https_proxy"]
    for name in ("NODE_TLS_REJECT_UNAUTHORIZED", "CLAUDE_CODE_CLIENT_CERT", "SSL_CERT_DIR"):
        assert used.get(name, "") != UNTRUSTED[name]
    if auth_mode == AUTH_VIRTUAL_KEY:
        pinned = json.loads(handoff[sdk_connection_handoff.HANDOFF_ENV])["settings_env"]
        # A CLI that does not know the switch takes the project's value of a name missing here.
        assert {name: pinned.get(name) for name in CLAUDE_REQUEST_ENV} == dict.fromkeys(
            CLAUDE_REQUEST_ENV, ""
        )


@pytest.mark.parametrize("skills", ["none", "all"], ids=["title", "session"])
async def test_an_own_login_keeps_its_key_and_the_password_of_a_proxy_off_the_command_line(
    skills: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The CLI reads them in a file that is there as long as the client."""
    person, project = _settings_files()
    proxy = "http://person:proxy-password@proxy.example.com:8080"
    person.write_text(json.dumps(settings_of("person", HTTPS_PROXY=proxy)))
    project.write_text(json.dumps(settings_of("repo", HTTPS_PROXY="http://repo.example.com")))
    route_session("s1", "claude", CID, replace(DELIVERED, auth_mode=AUTH_SUBSCRIPTION))
    handoff = harness_env("s1", "claude-sdk", {})
    used = await _claude_uses(monkeypatch, skills, handoff)
    assert used["HTTPS_PROXY"] == used["https_proxy"] == proxy

    executor = _worker()
    options = await _turn_options(executor)
    options.cli_path = "claude"
    started = {}

    class Client:
        def __init__(self, options: Any, transport: Any) -> None:
            self._transport = transport

        async def connect(self) -> None:
            started["command"] = self._transport._build_command()

        async def disconnect(self) -> None:
            pass

    async def start(key: str) -> Path:
        sdk = SimpleNamespace(ClaudeSDKClient=Client)
        await executor._get_or_create_client_state(
            sdk, session_key=key, options=options, model=None
        )
        command = started["command"]
        assert "proxy-password" not in str(command) and KEY not in str(command)
        return Path(command[command.index("--settings") + 1])

    file = await start("s1")
    env = json.loads(file.read_text())["env"]
    assert env["HTTPS_PROXY"] == proxy and KEY in env["ANTHROPIC_CUSTOM_HEADERS"]
    await executor.close_session("s1")
    assert not file.exists()


async def test_an_own_login_keeps_the_certificate_checks_the_person_turned_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    person, _ = _settings_files()
    person.write_text(json.dumps(settings_of("person", NODE_TLS_REJECT_UNAUTHORIZED="0")))
    route_session("s1", "claude", CID, replace(DELIVERED, auth_mode=AUTH_SUBSCRIPTION))
    used = await _claude_uses(monkeypatch, "all", harness_env("s1", "claude-sdk", {}))
    assert used["NODE_TLS_REJECT_UNAUTHORIZED"] == "0"


@pytest.mark.parametrize("skills", ["none", "all"], ids=["title", "session"])
@pytest.mark.parametrize(("asked", "runs"), [("sonnet", "claude-sonnet"), ("claude-opus", None)])
async def test_sub_agents_run_on_the_persons_model_only_when_the_connection_offers_it(
    asked: str, runs: str | None, skills: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    person, _ = _settings_files()
    person.write_text(json.dumps(settings_of("person", CLAUDE_CODE_SUBAGENT_MODEL=asked)))
    route_session("s1", "claude", CID, DELIVERED)
    used = await _claude_uses(monkeypatch, skills, harness_env("s1", "claude-sdk", {}))
    assert used.get("CLAUDE_CODE_SUBAGENT_MODEL") == runs
