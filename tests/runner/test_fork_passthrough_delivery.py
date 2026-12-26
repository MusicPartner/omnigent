"""What each primary harness is handed for a connection, on the passthrough key and on the
inference API key: Claude and Codex (native and SDK), Copilot SDK and Copilot CLI."""

from __future__ import annotations

import functools
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from omnigent._fork.copilot_routes import cli_provider_env, route_model, sdk_provider_config
from omnigent.gateway_models import (
    AUTH_SUBSCRIPTION,
    AUTH_VIRTUAL_KEY,
    CONNECTION_KEY_MISSING,
    PASSTHROUGH_KEY_MISSING,
)
from omnigent.inner.copilot_provider import KEY_ENV, provider_from_env, route_family
from omnigent.inner.sdk_connection_handoff import take_handoff
from omnigent.model_routes import SignInToken
from omnigent.project_connections import ProjectConnectionError
from omnigent.runner import copilot_github_token, harness_connection
from omnigent.runner.copilot_github_token import find_copilot_sign_in, token_directories
from omnigent.runner.managed_connection_delivery import (
    CODEX_KEY_ENV,
    CODEX_PROVIDER_ID,
    COPILOT_SIGN_IN_NEEDED,
    DeliveredConnection,
    claude_env,
    claude_settings_env,
    codex_config_overrides,
    codex_env,
    copilot_passthrough_provider,
    fetch_managed_connection,
)
from omnigent.runtime import launch_contributions
from tests._helpers.managed_route import (
    SERVER_URL,
    forget_sessions,
    harness_env,
    prepare,
    routed_labels,
)

GATEWAY = "https://gateway.example.com"
INFERENCE = "sk-inference-1234567890abcdef"
PASS = "pk-passthrough-1234567890abcd"
GITHUB = "fixture-github-token-not-real"
MODELS = (
    {"id": "openai:gpt-6-luna", "default": True, "harnesses": ["codex", "copilot"]},
    {"id": "claude-haiku-5-5", "harnesses": ["claude", "copilot"]},
)


def _delivered(*, passthrough: bool, **fields: Any) -> DeliveredConnection:
    values: dict[str, Any] = {
        "connection_id": "c1",
        "base_url": f"{GATEWAY}/v1/model-router",
        "api_key": PASS if passthrough else INFERENCE,
        "models": MODELS,
        "anthropic_base_url": f"{GATEWAY}/v1/anthropic",
        "auth_mode": AUTH_SUBSCRIPTION if passthrough else AUTH_VIRTUAL_KEY,
        "headers": (("X-Archestra-Session-Id", "s1"),),
        "openai_base_url": f"{GATEWAY}/v1/openai",
        "copilot_base_url": f"{GATEWAY}/v1/github-copilot",
        **fields,
    }
    return DeliveredConnection(**values)


@pytest.fixture(autouse=True)
def _clean_routes() -> Iterator[None]:
    yield
    forget_sessions()


async def _routed(family: str, harness: str, delivered: DeliveredConnection) -> None:
    """Session ``s1`` routed for *family*, with *delivered* as the server's reply."""

    async def fetch(_connection_id: str, **_kwargs: Any) -> DeliveredConnection:
        return delivered

    launch_contributions.note_session_labels("s1", routed_labels(family, "c1"))
    await prepare("s1", harness, fetch=fetch)


class _SignIn:
    """A host's Copilot sign-in: the adapter ``sign_in_adapter("copilot")`` answers with."""

    family = "copilot"

    def __init__(self, token: str | None) -> None:
        self._token = token

    def token(self, *, host: str | None = None) -> SignInToken | None:
        if self._token is None:
            return None
        return SignInToken(self._token, "github.com", "vendor-login")

    def present(self, *, host: str | None = None) -> bool:
        return self._token is not None


def _host_sign_in(monkeypatch: pytest.MonkeyPatch, token: str | None) -> None:
    monkeypatch.setattr(harness_connection, "sign_in_adapter", lambda family: _SignIn(token))


# -- the GitHub Copilot sign-in of the host ---------------------------------------------


def _apps(directory: Path, entries: object, name: str = "apps.json") -> None:
    directory.mkdir(parents=True, exist_ok=True)
    text = entries if isinstance(entries, str) else json.dumps(entries)
    (directory / name).write_text(text, encoding="utf-8")


def _entry(token: object) -> dict[str, object]:
    return {"user": "octo", "oauth_token": token, "githubAppId": "Iv1.fixture"}


def _read_token(home: Path) -> str | None:
    found = find_copilot_sign_in({}, home=home)
    return found.token if found is not None else None


def test_the_token_directories_follow_the_platform(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    local = tmp_path / "local"
    monkeypatch.setattr(copilot_github_token.sys, "platform", "win32")
    assert token_directories({"LOCALAPPDATA": str(local)}, home=tmp_path) == [
        local / "github-copilot",
        tmp_path / ".config" / "github-copilot",
    ]
    monkeypatch.setattr(copilot_github_token.sys, "platform", "linux")
    # LOCALAPPDATA means nothing off Windows.
    assert token_directories({"LOCALAPPDATA": str(local)}, home=tmp_path) == [
        tmp_path / ".config" / "github-copilot"
    ]
    assert token_directories({"XDG_CONFIG_HOME": str(tmp_path / "xdg")}, home=tmp_path) == [
        tmp_path / "xdg" / "github-copilot",
        tmp_path / ".config" / "github-copilot",
    ]


def test_the_token_is_read_from_the_github_com_entry(tmp_path: Path) -> None:
    directory = tmp_path / ".config" / "github-copilot"
    _apps(directory, {"github.com:Iv1.fixture": _entry(GITHUB)})
    assert _read_token(tmp_path) == GITHUB


@pytest.mark.parametrize(
    "entries",
    [
        "{not json",
        "[]",
        {},
        {"github.com:Iv1.fixture": "fixture-not-an-object"},
        {"github.com:Iv1.fixture": {"user": "octo"}},
        {"github.com:Iv1.fixture": _entry("")},
        {"github.com:Iv1.fixture": _entry(12345)},
        {"github.com:Iv1.fixture": _entry("fixture with space")},
        {"github.com:Iv1.fixture": _entry("fixture-with\nnewline")},
        # Another GitHub host's sign-in is not github.com's.
        {"ghe.example.com:Iv1.fixture": _entry(GITHUB)},
        {"github.community:Iv1.fixture": _entry(GITHUB)},
    ],
)
def test_a_missing_or_malformed_sign_in_reads_as_none(tmp_path: Path, entries: object) -> None:
    assert _read_token(tmp_path) is None
    _apps(tmp_path / ".config" / "github-copilot", entries)
    assert _read_token(tmp_path) is None


def test_with_several_entries_the_first_usable_github_com_one_wins(tmp_path: Path) -> None:
    directory = tmp_path / ".config" / "github-copilot"
    _apps(
        directory,
        {
            "ghe.example.com:Iv1.other": _entry("fixture-enterprise-token-not-real"),
            "github.com:Iv1.broken": _entry(""),
            "github.com:Iv1.fixture": _entry(GITHUB),
            "github.com": _entry("fixture-second-token-not-real"),
        },
    )
    assert _read_token(tmp_path) == GITHUB
    # ``apps.json`` is read before the older ``hosts.json``.
    _apps(directory, {"github.com": _entry("fixture-hosts-token-not-real")}, "hosts.json")
    assert _read_token(tmp_path) == GITHUB
    (directory / "apps.json").unlink()
    assert _read_token(tmp_path) == "fixture-hosts-token-not-real"


# -- Claude: native terminal and Claude SDK ---------------------------------------------


def test_claude_native_on_passthrough_keeps_its_login_and_sends_the_key_as_a_header() -> None:
    connection = _delivered(passthrough=True)
    env = claude_env(connection)
    assert env["ANTHROPIC_BASE_URL"] == f"{GATEWAY}/v1/anthropic"
    # No token variable: any would switch Claude Code off its claude.ai login.
    assert "ANTHROPIC_AUTH_TOKEN" not in env and "ANTHROPIC_API_KEY" not in env
    headers = env["ANTHROPIC_CUSTOM_HEADERS"].splitlines()
    assert headers == [
        "X-Archestra-Agent-Id: anthropic_claude_code",
        f"X-Archestra-Virtual-Key: {PASS}",
        "X-Archestra-Session-Id: s1",
    ]
    # The native launch pins the same headers in the session's settings file.
    assert claude_settings_env(connection)["ANTHROPIC_CUSTOM_HEADERS"] == "\n".join(headers)


def test_claude_native_on_the_inference_key_gets_the_key_as_its_token() -> None:
    connection = _delivered(passthrough=False)
    env = claude_env(connection)
    assert env["ANTHROPIC_AUTH_TOKEN"] == INFERENCE and env["ANTHROPIC_API_KEY"] == ""
    assert env["ANTHROPIC_CUSTOM_HEADERS"] == "X-Archestra-Session-Id: s1"
    assert INFERENCE not in json.dumps(claude_settings_env(connection))


async def test_claude_sdk_on_passthrough_keeps_its_login() -> None:
    await _routed("claude", "claude-sdk", _delivered(passthrough=True))
    route = launch_contributions._sessions["s1"].route
    assert route is not None and route.own_login is True
    taken = take_handoff(dict(harness_env("s1", "claude-sdk", {})))
    assert taken is not None and taken.family == "claude"
    assert "ANTHROPIC_AUTH_TOKEN" not in taken.env and "ANTHROPIC_API_KEY" not in taken.env
    assert f"X-Archestra-Virtual-Key: {PASS}" in taken.env["ANTHROPIC_CUSTOM_HEADERS"]
    # The passthrough key stays out of the argv-visible settings.
    assert PASS not in json.dumps(taken.settings_env)


async def test_claude_sdk_on_the_inference_key_gets_the_key_as_its_token() -> None:
    await _routed("claude", "claude-sdk", _delivered(passthrough=False))
    route = launch_contributions._sessions["s1"].route
    assert route is not None and route.own_login is False
    taken = take_handoff(dict(harness_env("s1", "claude-sdk", {})))
    assert taken is not None and taken.env["ANTHROPIC_AUTH_TOKEN"] == INFERENCE
    assert INFERENCE not in json.dumps(taken.settings_env)


# -- Codex: native terminal and Codex SDK -----------------------------------------------


def _assert_codex_passthrough(overrides: list[str]) -> None:
    provider = overrides[-1]
    assert overrides[0] == f'model_provider="{CODEX_PROVIDER_ID}"'
    # Archestra's OpenAI proxy takes the bare model name.
    assert 'model="gpt-6-luna"' in overrides
    assert f'base_url="{GATEWAY}/v1/openai"' in provider
    assert "requires_openai_auth=true" in provider and "env_key" not in provider
    assert f'env_http_headers={{"X-Archestra-Virtual-Key"="{CODEX_KEY_ENV}"}}' in provider
    assert '"X-Archestra-Agent-Id"="openai_codex"' in provider
    assert PASS not in "".join(overrides)


def _assert_codex_inference(overrides: list[str]) -> None:
    provider = overrides[-1]
    assert 'model="openai:gpt-6-luna"' in overrides
    assert f'base_url="{GATEWAY}/v1/model-router"' in provider
    assert f'env_key="{CODEX_KEY_ENV}"' in provider
    assert "requires_openai_auth" not in provider and "X-Archestra-Agent-Id" not in provider
    assert INFERENCE not in "".join(overrides)


def test_codex_native_on_passthrough_keeps_its_login_and_sends_the_key_as_a_header() -> None:
    connection = _delivered(passthrough=True)
    _assert_codex_passthrough(codex_config_overrides(connection))
    # The key is only in the environment the provider's header reads.
    assert codex_env(connection) == {CODEX_KEY_ENV: PASS}


def test_codex_on_passthrough_without_an_openai_proxy_is_refused() -> None:
    # Never fall back to the model router with the person's own Codex login.
    with pytest.raises(ProjectConnectionError, match="no OpenAI proxy"):
        codex_config_overrides(_delivered(passthrough=True, openai_base_url=""))


def test_codex_native_on_the_inference_key_sends_the_key_as_its_bearer() -> None:
    connection = _delivered(passthrough=False)
    _assert_codex_inference(codex_config_overrides(connection))
    assert codex_env(connection) == {CODEX_KEY_ENV: INFERENCE}


async def test_codex_sdk_on_passthrough_keeps_its_login() -> None:
    await _routed("codex", "codex", _delivered(passthrough=True))
    env = harness_env("s1", "codex", {})
    taken = take_handoff(dict(env))
    assert taken is not None and taken.env == {CODEX_KEY_ENV: PASS}
    _assert_codex_passthrough(list(taken.config_overrides))
    assert env["HARNESS_CODEX_MODEL"] == "gpt-6-luna"


async def test_codex_sdk_on_the_inference_key_sends_the_key_as_its_bearer() -> None:
    await _routed("codex", "codex", _delivered(passthrough=False))
    taken = take_handoff(dict(harness_env("s1", "codex", {})))
    assert taken is not None and taken.env == {CODEX_KEY_ENV: INFERENCE}
    _assert_codex_inference(list(taken.config_overrides))


# -- Copilot: SDK and CLI (ACP) -------------------------------------------------------------


def test_the_copilot_passthrough_provider_is_archestras_copilot_proxy() -> None:
    base_url, key, models, headers = copilot_passthrough_provider(
        _delivered(passthrough=True), GITHUB
    )
    assert (base_url, key) == (f"{GATEWAY}/v1/github-copilot", GITHUB)
    assert headers == (
        ("X-Archestra-Agent-Id", "github_copilot_cli"),
        ("X-Archestra-Virtual-Key", PASS),
        ("X-Archestra-Session-Id", "s1"),
    )
    # A model that names no API gets its vendor's.
    assert [(m["id"], m["wire_api"]) for m in models] == [
        ("openai:gpt-6-luna", "responses"),
        ("claude-haiku-5-5", "chat"),
    ]


def test_copilot_passthrough_without_a_sign_in_or_proxy_is_refused() -> None:
    with pytest.raises(ProjectConnectionError) as refused:
        copilot_passthrough_provider(_delivered(passthrough=True), None)
    assert refused.value.message == COPILOT_SIGN_IN_NEEDED
    assert "Sign in to GitHub Copilot on this host" in COPILOT_SIGN_IN_NEEDED
    with pytest.raises(ProjectConnectionError, match="no GitHub Copilot proxy"):
        copilot_passthrough_provider(_delivered(passthrough=True, copilot_base_url=""), GITHUB)


@pytest.mark.parametrize("harness", ["copilot", "acp"])
async def test_copilot_on_passthrough_sends_the_hosts_github_token_and_the_key_as_a_header(
    harness: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _host_sign_in(monkeypatch, GITHUB)
    await _routed("copilot", harness, _delivered(passthrough=True))
    env = harness_env("s1", harness)
    # The GitHub token is only in the key variable, never in the provider description.
    assert env[KEY_ENV] == GITHUB and GITHUB not in "".join(
        v for k, v in env.items() if k != KEY_ENV
    )
    assert INFERENCE not in repr(env)
    provider = provider_from_env(env)
    assert provider is not None and GITHUB not in repr(provider)
    model = route_model(provider, None)
    assert model == "openai:gpt-6-luna"
    headers = {
        "X-Archestra-Agent-Id": "github_copilot_cli",
        "X-Archestra-Virtual-Key": PASS,
        "X-Archestra-Session-Id": "s1",
    }
    if harness == "copilot":
        # The Copilot SDK session provider.
        assert sdk_provider_config(provider, model) == {
            "type": "openai",
            "base_url": f"{GATEWAY}/v1/github-copilot",
            "api_key": GITHUB,
            "wire_api": "responses",
            "vision": False,
            "headers": headers,
        }
    else:
        # The Copilot CLI agent's provider environment.
        assert cli_provider_env(provider, model) == {
            "COPILOT_PROVIDER_TYPE": "openai",
            "COPILOT_PROVIDER_BASE_URL": f"{GATEWAY}/v1/github-copilot",
            "COPILOT_PROVIDER_API_KEY": GITHUB,
            "COPILOT_PROVIDER_WIRE_API": "responses",
            "COPILOT_TELEMETRY_DISABLED": "true",
            "COPILOT_MODEL": model,
            "COPILOT_PROVIDER_HEADERS": "\n".join(f"{k}: {v}" for k, v in headers.items()),
        }


@pytest.mark.parametrize("harness", ["copilot", "acp"])
async def test_copilot_on_passthrough_is_refused_on_a_host_without_a_github_sign_in(
    harness: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _host_sign_in(monkeypatch, None)
    await _routed("copilot", harness, _delivered(passthrough=True))
    with pytest.raises(ProjectConnectionError) as refused:
        harness_env("s1", harness)
    assert refused.value.message == COPILOT_SIGN_IN_NEEDED


@pytest.mark.parametrize("harness", ["copilot", "acp"])
async def test_copilot_on_the_inference_key_never_reads_the_github_sign_in(
    harness: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    def never(family: str) -> _SignIn:
        raise AssertionError("the GitHub sign-in is read only for a passthrough session")

    monkeypatch.setattr(harness_connection, "sign_in_adapter", never)
    await _routed("copilot", harness, _delivered(passthrough=False))
    env = harness_env("s1", harness)
    provider = provider_from_env(env)
    assert provider is not None and env[KEY_ENV] == INFERENCE
    assert route_family(provider).base_url == f"{GATEWAY}/v1/model-router"
    assert provider.headers == (("X-Archestra-Session-Id", "s1"),)
    config = sdk_provider_config(provider, route_model(provider, None))
    assert config["api_key"] == INFERENCE and "X-Archestra-Virtual-Key" not in config["headers"]
    assert cli_provider_env(provider, None)["COPILOT_PROVIDER_API_KEY"] == INFERENCE


# -- a connection that stores no key for the session's harness ---------------------------


def _server(reply: dict[str, Any]) -> Any:
    """The broker fetch of a runner whose server answers *reply*."""
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _request: httpx.Response(200, json=reply))
    )
    return functools.partial(
        fetch_managed_connection,
        client=client,
        environ={"OMNIGENT_HOST_ID": "h1", "OMNIGENT_HOST_TOKEN": "t"},
    )


_SANDBOX = {"OMNIGENT_HOST_ID": "h1", "OMNIGENT_HOST_TOKEN": "t"}


@pytest.mark.parametrize(
    ("answer", "environ", "reason", "remedy"),
    [
        (httpx.Response(200), {}, "neither a launch token", "Restart Omnigent on this host"),
        (httpx.ConnectError("x"), _SANDBOX, "unreachable (ConnectError)", "Check this host's"),
        (httpx.Response(503), _SANDBOX, "answered 503", "ask the server's administrator"),
        (httpx.Response(200, text="<"), _SANDBOX, "unreadable", "ask the server's administrator"),
        (
            httpx.Response(200, json={"connected": False}),
            _SANDBOX,
            "not bound",
            "Model connections in the project's settings",
        ),
    ],
)
async def test_a_failed_fetch_says_what_to_do_and_claims_no_enforcement(
    answer: httpx.Response | Exception, environ: dict[str, str], reason: str, remedy: str
) -> None:
    """The server's answer is missing, so nobody knows whether the project enforces it."""

    def respond(_request: httpx.Request) -> httpx.Response:
        if isinstance(answer, Exception):
            raise answer
        return answer

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        with pytest.raises(ProjectConnectionError) as refused:
            await fetch_managed_connection(
                "c1", session_id="s1", server_url=SERVER_URL, client=client, environ=environ
            )
    message = refused.value.message
    assert reason in message and remedy in message
    assert "enforce" not in message
    assert message.endswith("The session was not started on another credential.")


async def test_the_fetched_reply_carries_the_copilot_proxy_and_the_auth_mode() -> None:
    reply = {
        "connected": True,
        "base_url": f"{GATEWAY}/v1/model-router",
        "copilot_base_url": f"{GATEWAY}/v1/github-copilot",
        "api_key": PASS,
        "auth_mode": AUTH_SUBSCRIPTION,
    }
    fetched = await _server(reply)("c1", session_id="s1", server_url=SERVER_URL)
    assert fetched.subscription and fetched.copilot_base_url == f"{GATEWAY}/v1/github-copilot"
    assert PASS not in repr(fetched)


@pytest.mark.parametrize(
    ("problem", "wording", "key"),
    [
        (
            PASSTHROUGH_KEY_MISSING,
            "keeps your own login and needs a passthrough key, and the connection has none",
            "Add the passthrough key under Settings > Model connections",
        ),
        (
            CONNECTION_KEY_MISSING,
            "needs an Inference API key, and the connection has none",
            "Add the Inference API key under Settings > Model connections",
        ),
    ],
)
@pytest.mark.parametrize(
    ("family", "harness", "label"),
    [
        ("claude", "claude-native", "Claude"),
        ("claude", "claude-sdk", "Claude"),
        ("codex", "codex-native", "Codex"),
        ("codex", "codex", "Codex"),
        ("copilot", "copilot", "Copilot"),
        ("copilot", "acp", "Copilot"),
    ],
)
async def test_a_missing_key_refuses_every_harness_with_a_message_on_the_session(
    problem: str, wording: str, key: str, family: str, harness: str, label: str
) -> None:
    from omnigent.runner.native import orchestration as native

    fetch = _server({"connected": False, "problem": problem, "family": family})
    with pytest.raises(ProjectConnectionError) as refused:
        await fetch("c1", session_id="s1", server_url=SERVER_URL)
    message = refused.value.message
    assert message.startswith(f"{label} on this project's connection {wording}.")
    assert key in message and "not started on another key or credential" in message
    if harness.endswith("-native"):
        # A native launch fetches at start: the failure carries the refusal, not a
        # pointer to the runner log.
        payload = native._native_terminal_start_error_payload(
            refused.value, label, session_id="s1"
        )
        assert payload["message"] == f"{message} Error ID: {payload['error_id']}."
        other = native._native_terminal_start_error_payload(
            RuntimeError("x"), label, session_id="s1"
        )
        # Another failure keeps its own (platform-dependent) wording, never the refusal.
        assert key not in other["message"] and label + " on this project's" not in other["message"]
        return
    # An SDK or ACP launch: the spawn is refused with the same message.
    launch_contributions.note_session_labels("s1", routed_labels(family, "c1"))
    await prepare("s1", fetch=fetch)
    with pytest.raises(ProjectConnectionError) as spawn:
        harness_env("s1", harness)
    assert spawn.value.message == message
