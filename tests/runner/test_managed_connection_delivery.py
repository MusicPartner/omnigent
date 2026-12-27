"""Runner-side delivery of a managed connection: fetch, environment and Codex provider block."""

from __future__ import annotations

import json
import tomllib
from pathlib import Path

import httpx
import pytest

from omnigent.project_connections import ProjectConnectionError, ambient_credentials_to_strip
from omnigent.runner.managed_connection_delivery import (
    CODEX_KEY_ENV,
    CODEX_PROVIDER_ID,
    DeliveredConnection,
    claude_env,
    claude_model_for,
    claude_settings_env,
    codex_config_overrides,
    codex_env,
    codex_model_entry,
    fetch_managed_connection,
    pin_claude_settings_env,
)

KEY = "sk-live-1234567890abcdef"
CID = "c" * 32
SID = "conv_1"
ENV = {"OMNIGENT_HOST_ID": "host1", "OMNIGENT_HOST_TOKEN": "launch-token"}
MODELS = (
    {"id": "fast", "context_window": 128000},
    {"id": "main", "default": True, "context_window": 200000},
)


def _connection(models: tuple[dict, ...] = MODELS) -> DeliveredConnection:
    return DeliveredConnection(CID, "https://gateway.example.com/v1/router", KEY, models)


def _client(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def test_fetch_uses_the_broker_with_the_launch_token_and_connection_id() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200,
            json={
                "connected": True,
                "owner": "alice",
                "base_url": "https://gateway.example.com",
                "api_key": KEY,
                "models": [{"id": "m"}, "ignored"],
            },
        )

    async with _client(handler) as client:
        fetched = await fetch_managed_connection(
            CID,
            session_id=SID,
            server_url="https://omnigent.example.com/",
            client=client,
            environ=ENV,
        )
    assert fetched.api_key == KEY and fetched.models == ({"id": "m"},)
    assert KEY not in repr(fetched)
    request = seen[0]
    assert request.url.path == "/v1/hosts/host1/credentials/managed_connections"
    assert request.url.params["connection"] == CID
    assert request.url.params["session"] == SID
    assert request.headers["x-omnigent-host-token"] == "launch-token"
    assert KEY not in str(request.url)


@pytest.mark.parametrize("environ", [{}, {"OMNIGENT_HOST_ID": "h"}, {"OMNIGENT_HOST_TOKEN": "t"}])
async def test_a_runner_without_any_token_refuses(environ: dict[str, str]) -> None:
    with pytest.raises(ProjectConnectionError, match="no valid token"):
        await fetch_managed_connection(
            CID, session_id=SID, server_url="https://x.example.com", environ=environ
        )


async def test_a_personal_host_runner_asks_for_its_session_with_its_own_credentials() -> None:
    # No launch token: the runner signs in as the owner and proves its session binding.
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200,
            json={"connected": True, "base_url": "https://gateway.example.com", "api_key": KEY},
        )

    async def sign_in(server_url: str) -> dict[str, str]:
        assert server_url == "https://omnigent.example.com/"
        return {"Authorization": "Bearer user-token"}

    async with _client(handler) as client:
        fetched = await fetch_managed_connection(
            CID,
            session_id=SID,
            server_url="https://omnigent.example.com/",
            client=client,
            environ={"OMNIGENT_RUNNER_TUNNEL_BINDING_TOKEN": "binding"},
            auth_headers=sign_in,
        )
    assert fetched.api_key == KEY
    request = seen[0]
    assert request.url.path == f"/v1/managed-connections/{CID}/session-credential"
    assert dict(request.url.params) == {"session": SID}
    assert request.headers["authorization"] == "Bearer user-token"
    assert request.headers["x-omnigent-runner-tunnel-token"] == "binding"
    assert "x-omnigent-host-token" not in request.headers


@pytest.mark.parametrize(
    ("response", "message"),
    [
        (httpx.Response(401, json={"detail": f"unauthenticated {KEY}"}), "answered 401"),
        (httpx.Response(404, text=KEY), "answered 404"),
        (httpx.Response(200, json={"connected": False, "api_key": KEY}), "no longer use it"),
        (httpx.Response(200, text=f"not json {KEY}"), "unreadable"),
        (
            httpx.Response(200, json={"connected": True, "base_url": "u", "api_key": ""}),
            "no longer use it",
        ),
    ],
)
async def test_unusable_answers_refuse_without_leaking(
    response: httpx.Response, message: str
) -> None:
    async with _client(lambda request: response) as client:
        with pytest.raises(ProjectConnectionError, match=message) as refused:
            await fetch_managed_connection(
                CID, session_id=SID, server_url="https://x.example.com", client=client, environ=ENV
            )
    refusal = str(refused.value)
    assert "require" not in refusal
    for secret in (KEY, *ENV.values()):
        assert secret not in refusal


async def test_an_unreachable_broker_refuses() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down", request=request)

    async with _client(handler) as client:
        with pytest.raises(ProjectConnectionError, match="can't reach the server"):
            await fetch_managed_connection(
                CID, session_id=SID, server_url="https://x.example.com", client=client, environ=ENV
            )


def test_default_model_is_the_marked_one_else_the_first() -> None:
    assert _connection().default_model("codex") == MODELS[1]
    assert _connection(({"id": "a"}, {"id": "b"})).default_model("claude") == {"id": "a"}
    assert _connection(()).default_model("codex") is None


def test_claude_env_uses_the_anthropic_url_and_model_name_when_delivered() -> None:
    connection = DeliveredConnection(
        CID,
        "https://gateway.example.com/v1/model-router",
        KEY,
        ({"id": "anthropic:claude-haiku-5-5", "anthropic_id": "claude-haiku-5-5"},),
        "https://gateway.example.com/v1/anthropic",
    )
    env = claude_env(connection)
    assert env["ANTHROPIC_BASE_URL"] == "https://gateway.example.com/v1/anthropic"
    assert env["ANTHROPIC_MODEL"] == "claude-haiku-5-5"


def test_claude_env_routes_every_tier_through_the_default_model_with_an_empty_api_key() -> None:
    env = claude_env(_connection())
    assert env["ANTHROPIC_BASE_URL"] == "https://gateway.example.com/v1/router"
    assert env["ANTHROPIC_AUTH_TOKEN"] == KEY
    assert env["ANTHROPIC_API_KEY"] == ""
    assert {
        env[name]
        for name in (
            "ANTHROPIC_MODEL",
            "ANTHROPIC_DEFAULT_OPUS_MODEL",
            "ANTHROPIC_DEFAULT_SONNET_MODEL",
            "ANTHROPIC_DEFAULT_HAIKU_MODEL",
            "ANTHROPIC_SMALL_FAST_MODEL",
        )
    } == {"main"}
    assert "ANTHROPIC_MODEL" not in claude_env(_connection(()))


def test_claude_env_points_each_short_name_at_the_model_a_launch_with_it_gets() -> None:
    connection = _connection(
        (
            {"id": "gw/claude-haiku-5-5", "default": True},
            {"id": "gw/claude-opus-4-8"},
            {"id": "gw/claude-opus-5-5"},
        )
    )
    env = claude_env(connection)
    assert env["ANTHROPIC_MODEL"] == env["ANTHROPIC_SMALL_FAST_MODEL"] == "gw/claude-haiku-5-5"
    assert env["ANTHROPIC_DEFAULT_HAIKU_MODEL"] == "gw/claude-haiku-5-5"
    assert env["ANTHROPIC_DEFAULT_OPUS_MODEL"] == claude_model_for(connection, "opus")
    assert env["ANTHROPIC_DEFAULT_OPUS_MODEL"] == "gw/claude-opus-5-5"
    # The connection offers no Sonnet, so a sub-agent asking for one still gets a served model.
    assert env["ANTHROPIC_DEFAULT_SONNET_MODEL"] == "gw/claude-haiku-5-5"
    assert "ANTHROPIC_DEFAULT_FABLE_MODEL" not in env


def test_claude_env_names_an_offered_fable_model() -> None:
    env = claude_env(_connection((*MODELS, {"id": "gw/claude-fable-5-2"})))
    assert env["ANTHROPIC_DEFAULT_FABLE_MODEL"] == "gw/claude-fable-5-2"


def test_claude_settings_env_pins_the_endpoint_and_switches_without_the_key() -> None:
    env = claude_settings_env(_connection())
    assert KEY not in env.values()
    assert env["ANTHROPIC_BASE_URL"] == "https://gateway.example.com/v1/router"
    assert env["ANTHROPIC_MODEL"] == "main"
    assert env["ANTHROPIC_API_KEY"] == ""


@pytest.mark.parametrize(
    "switch",
    # Every provider switch in Claude Code 2.1.332, 2.1.337 and 2.1.358; each has its own base URL.
    ["BEDROCK", "VERTEX", "FOUNDRY", "ANTHROPIC_AWS", "ANTHROPIC_GOOGLE_CLOUD", "MANTLE"],
)
def test_no_provider_switch_can_move_a_claude_session_off_its_connection(switch: str) -> None:
    name = f"CLAUDE_CODE_USE_{switch}"
    assert claude_settings_env(_connection())[name] == "0"
    assert name in ambient_credentials_to_strip("claude")


def test_pin_writes_the_endpoint_into_the_generated_settings_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnigent.harnesses.claude_native import bridge

    monkeypatch.setattr(bridge, "_BRIDGE_ROOT", tmp_path)
    args = bridge.augment_claude_args(("--model", "main"), bridge_dir=tmp_path / "conv_pin")
    settings_path = Path(args[args.index("--settings") + 1])
    hooks = json.loads(settings_path.read_text(encoding="utf-8"))["hooks"]

    pin_claude_settings_env(args, claude_settings_env(_connection()))

    written = json.loads(settings_path.read_text(encoding="utf-8"))
    assert written["hooks"] == hooks
    assert written["env"]["ANTHROPIC_BASE_URL"] == "https://gateway.example.com/v1/router"
    assert written["env"]["CLAUDE_CODE_USE_BEDROCK"] == "0"
    assert KEY not in settings_path.read_text(encoding="utf-8")


def test_pin_without_env_leaves_args_alone_and_without_settings_refuses() -> None:
    pin_claude_settings_env(["--model", "main"], {})
    with pytest.raises(ProjectConnectionError, match="without a settings file"):
        pin_claude_settings_env(["--model", "main"], {"ANTHROPIC_BASE_URL": "x"})


def test_codex_provider_block_names_the_env_var_and_never_holds_the_key() -> None:
    overrides = codex_config_overrides(_connection())
    assert KEY not in "".join(overrides)
    parsed = {}
    for override in overrides:
        key, _, value = override.partition("=")
        parsed[key] = tomllib.loads(f"v = {value}")["v"]
    assert parsed["model_provider"] == CODEX_PROVIDER_ID
    assert parsed["model"] == "main" and parsed["model_context_window"] == 200000
    provider = parsed[f"model_providers.{CODEX_PROVIDER_ID}"]
    assert provider["base_url"] == "https://gateway.example.com/v1/router"
    assert provider["env_key"] == CODEX_KEY_ENV and provider["wire_api"] == "responses"
    assert codex_env(_connection()) == {CODEX_KEY_ENV: KEY}


def test_codex_overrides_without_models_omit_the_model() -> None:
    keys = [o.partition("=")[0] for o in codex_config_overrides(_connection(()))]
    assert keys == ["model_provider", f"model_providers.{CODEX_PROVIDER_ID}"]


def test_claude_model_pick_matches_stored_or_bare_id_and_delivers_the_bare_name() -> None:
    connection = DeliveredConnection(
        CID,
        "https://gateway.example.com/v1/model-router",
        KEY,
        (
            {"id": "anthropic:claude-haiku-5-5", "anthropic_id": "claude-haiku-5-5"},
            {"id": "anthropic:claude-sonnet-5", "anthropic_id": "claude-sonnet-5"},
        ),
        "https://gateway.example.com/v1/anthropic",
    )
    assert claude_model_for(connection, "anthropic:claude-sonnet-5") == "claude-sonnet-5"
    assert claude_model_for(connection, "claude-sonnet-5") == "claude-sonnet-5"
    assert claude_model_for(connection, "other") == "other"
    assert claude_model_for(connection, None) == "claude-haiku-5-5"


def test_a_claude_alias_runs_that_family_not_the_connection_default() -> None:
    connection = DeliveredConnection(
        CID,
        "https://gateway.example.com/v1/model-router",
        KEY,
        (
            {
                "id": "anthropic:claude-haiku-5-5",
                "anthropic_id": "claude-haiku-5-5",
                "default": True,
            },
            {"id": "anthropic:claude-opus-5-5", "anthropic_id": "claude-opus-5-5"},
        ),
        "https://gateway.example.com/v1/anthropic",
    )
    assert claude_model_for(connection, "opus") == "claude-opus-5-5"
    assert claude_model_for(connection, "fable") == "fable"
    # Claude Code reads the context marker itself, so it stays on the connection's name.
    for requested in ("opus[1m]", "claude-opus-5-5[1m]", "anthropic:claude-opus-5-5[1m]"):
        assert claude_model_for(connection, requested) == "claude-opus-5-5[1m]"
    assert claude_model_for(connection, "fable[1m]") == "fable[1m]"


def test_a_bare_codex_model_name_picks_the_offered_entry() -> None:
    connection = _connection(({"id": "openai:gpt-6-luna"}, {"id": "openai:gpt-6-astra"}))
    assert codex_model_entry(connection, "gpt-6-astra") == {"id": "openai:gpt-6-astra"}
    assert codex_model_entry(connection, "gpt-9") == {"id": "gpt-9"}
    # Only Claude Code has a context marker.
    assert codex_model_entry(connection, "gpt-6-astra[1m]") == {"id": "gpt-6-astra[1m]"}


def test_a_connection_without_models_for_the_family_keeps_the_requested_model() -> None:
    # Only GPT models listed: Claude and Codex sessions run the model they asked for.
    connection = _connection(({"id": "openai:gpt-6-luna", "harnesses": ["copilot"]},))
    assert claude_model_for(connection, "opus") == "opus"
    assert claude_model_for(connection, None) is None
    overrides = codex_config_overrides(connection, model_pick="gpt-6-astra")
    assert 'model="gpt-6-astra"' in overrides
