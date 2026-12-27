"""Enforce is a promise about every session in the project, whatever spelling it starts with."""

from __future__ import annotations

from pathlib import Path

import pytest

from omnigent.project_connections import (
    ProjectConnectionError,
    harness_family,
    require_applicable_connection,
    routed_family,
)

CID = "0123456789abcdef0123456789abcdef"


def _config(family: str, *, enforce: bool = True) -> dict[str, object]:
    return {
        "connections": {
            family: {"source": "managed", "connection_id": CID, "enforce": enforce},
        }
    }


@pytest.mark.parametrize(
    ("harness", "family"),
    [
        ("claude", "claude"),
        ("github-copilot", "copilot"),
        ("claude-sdk", "claude"),
        ("acp:copilot-cli", "copilot"),
    ],
)
def test_harness_aliases_resolve_to_their_connection_family(harness: str, family: str) -> None:
    assert harness_family(harness) == family


@pytest.mark.parametrize(
    ("family", "harness"),
    [("claude", "claude"), ("copilot", "github-copilot")],
)
def test_an_alias_is_routed_like_its_canonical_harness(family: str, harness: str) -> None:
    config = _config(family)
    require_applicable_connection(
        project_config=config, harness=harness, executor_auth=None, launch_args=None
    )
    assert routed_family(project_config=config, harness=harness, executor_auth=None) == family


@pytest.mark.parametrize(
    ("harness", "args", "named"),
    [
        ("copilot-native", ["--connect"], "--connect"),
        ("copilot-native", ["--connect=task-1"], "--connect"),
        ("copilot-native", ["--experimental", "--cloud"], "--cloud"),
        ("copilot-native", ["--environment", CID], "--environment"),
        ("copilot-native", ["--ahp=https://host.example.com"], "--ahp"),
        ("copilot-native", ["--resume=task-1"], "--resume"),
        ("copilot-native", ["--continue"], "--continue"),
        ("copilot-native", ["-r", "task-1"], "-r"),
        ("copilot-native", ["-rtask-1"], "-r"),
        ("copilot-native", ["-sr", "task-1"], "-r"),
        ("copilot-native", ["-ssrtask-1"], "-r"),
        ("copilot-native", ["--session-id", "task-1"], "--session-id"),
        ("copilot-native", ["--auth-token-env=OTHER_LOGIN"], "--auth-token-env"),
        ("copilot-native", ["--config-dir", "other"], "--config-dir"),
        # Copilot's help lists none of these, nor what a later version adds.
        ("copilot-native", ["--host=0.0.0.0"], "--host"),
        ("copilot-native", ["--port", "1"], "--port"),
        ("copilot-native", ["-sx"], "-x"),
        # These take no value, or can do without one.
        ("copilot-native", ["--banner", "--connect"], "--connect"),
        ("copilot-native", ["--allow-tool", "--connect"], "--connect"),
        ("copilot-native", ["--name=x", "--connect"], "--connect"),
        ("copilot-native", ["-nx", "--connect"], "--connect"),
        ("copilot-native", ["--added-later=team"], "--added-later"),
        ("codex-native", ["--search", "--profile=team"], "--profile"),
        ("codex-native", ["-p", "team"], "-p"),
        ("codex-native", ["--oss"], "--oss"),
        ("codex-native", ["-c", "model_provider=team"], "-c model_provider"),
        ("codex-native", ["-c", "profile=team"], "-c profile"),
        ("claude-native", ["--settings", "team.json"], "--settings"),
        ("claude-native", ["--teleport=task-1"], "--teleport"),
    ],
)
def test_launch_arguments_cannot_leave_an_enforced_connection(
    harness: str, args: list[str], named: str
) -> None:
    family = harness.removesuffix("-native")

    def check(config: dict[str, object], launch_args: list[str]) -> None:
        require_applicable_connection(
            project_config=config, harness=harness, executor_auth=None, launch_args=launch_args
        )

    with pytest.raises(ProjectConnectionError, match=f"the launch argument {named} could"):
        check(_config(family), args)
    check(_config(family, enforce=False), args)
    check(_config(family), ["--model", "team-model", "--", *args])


def test_an_auto_harness_is_refused_when_the_project_enforces() -> None:
    with pytest.raises(ProjectConnectionError, match="this agent can't use it"):
        require_applicable_connection(
            project_config=_config("claude"),
            harness="auto",
            executor_auth=None,
            launch_args=None,
        )


def test_an_unresolved_harness_is_allowed_when_no_connection_enforces() -> None:
    require_applicable_connection(
        project_config=_config("claude", enforce=False),
        harness="auto",
        executor_auth=None,
        launch_args=None,
    )


def test_a_bare_acp_agent_is_refused_when_the_copilot_connection_enforces() -> None:
    with pytest.raises(ProjectConnectionError, match="Copilot"):
        require_applicable_connection(
            project_config=_config("copilot"),
            harness="acp",
            executor_auth=None,
            launch_args=None,
        )


@pytest.mark.parametrize("family", ["claude", "codex", "copilot"])
@pytest.mark.parametrize("harness", ["acp", "acp:claude-code", "acp:other"])
def test_an_acp_agent_without_a_connection_family_is_refused_when_any_connection_enforces(
    family: str, harness: str
) -> None:
    with pytest.raises(ProjectConnectionError, match="this agent can't use it"):
        require_applicable_connection(
            project_config=_config(family),
            harness=harness,
            executor_auth=None,
            launch_args=None,
        )


def test_an_acp_agent_is_allowed_when_no_connection_enforces_or_it_is_routed() -> None:
    for config, harness in [
        (_config("claude", enforce=False), "acp:claude-code"),
        (_config("claude"), "acp:copilot-cli"),
    ]:
        require_applicable_connection(
            project_config=config, harness=harness, executor_auth=None, launch_args=None
        )


@pytest.mark.parametrize("harness", ["claude_sdk", "claude-sdk"])
def test_the_claude_sdk_executor_type_is_routed_and_enforced_like_the_harness(
    harness: str,
) -> None:
    assert harness_family(harness) == "claude"
    config = _config("claude")
    require_applicable_connection(
        project_config=config, harness=harness, executor_auth=None, launch_args=None
    )
    assert routed_family(project_config=config, harness=harness, executor_auth=None) == "claude"


def test_a_fork_copying_model_settings_runs_the_sources_harness_override() -> None:
    from omnigent._fork.project_connection_fork import fork_harness

    assert fork_harness(None, source_harness_override="claude-sdk", copy_model_settings=True) == (
        "claude-sdk"
    )
    assert (
        fork_harness(None, source_harness_override="claude-sdk", copy_model_settings=False) is None
    )
    assert fork_harness(
        "codex", source_harness_override="claude-sdk", copy_model_settings=True
    ) == ("codex")


def test_an_unrouted_session_cannot_move_into_an_enforcing_project() -> None:
    from omnigent.project_binding import refuse_move_into_enforcing_project

    with pytest.raises(ProjectConnectionError, match="requires its model connection"):
        refuse_move_into_enforcing_project(routing_label_value=None, new_config=_config("codex"))


@pytest.mark.parametrize(
    ("label", "config"),
    [
        (None, _config("codex", enforce=False)),
        (None, None),
        (None, {}),
        ("codex", _config("codex")),
    ],
)
def test_other_moves_are_not_refused(label: str | None, config: dict[str, object] | None) -> None:
    from omnigent.project_binding import refuse_move_into_enforcing_project

    refuse_move_into_enforcing_project(routing_label_value=label, new_config=config)


class _Flags:
    def enabled(self, _feature: object) -> bool:
        return True


class _Projects:
    def __init__(self, config: dict[str, object]) -> None:
        self._config = config

    def get(self, _project_id: str, *, user_id: str | None) -> object:
        from types import SimpleNamespace

        return SimpleNamespace(config=self._config)


async def _fork(
    source_labels: dict[str, str], *, switching: bool, harness: str, config: dict[str, object]
) -> object:
    from types import SimpleNamespace

    from omnigent._fork.project_connection_fork import fork_connection

    return await fork_connection(
        request=SimpleNamespace(
            headers={}, app=SimpleNamespace(state=SimpleNamespace(feature_flags=_Flags()))
        ),
        project_store=_Projects(config),
        project_id="p1",
        user_id="alice",
        source_labels=source_labels,
        switching_agent=switching,
        base_agent=SimpleNamespace(id="agent-1", bundle_location=None),
        agent_cache=None,
        harness=harness,
        launch_args=None,
    )


async def test_a_fork_to_another_agent_takes_that_harness_connection_not_the_sources() -> None:
    from omnigent.project_connections import (
        MANAGED_CONNECTION_LABEL_KEY,
        PROJECT_CONNECTION_LABEL_KEY,
    )

    claude_id = "fedcba9876543210fedcba9876543210"
    config = {
        "connections": {
            "codex": {"source": "managed", "connection_id": CID},
            "claude": {"source": "managed", "connection_id": claude_id},
        }
    }
    source = {PROJECT_CONNECTION_LABEL_KEY: "codex+isolated", MANAGED_CONNECTION_LABEL_KEY: CID}
    result = await _fork(source, switching=True, harness="claude-native", config=config)
    assert MANAGED_CONNECTION_LABEL_KEY in result.dropped_label_keys
    assert result.labels[MANAGED_CONNECTION_LABEL_KEY] == claude_id
    assert result.labels[PROJECT_CONNECTION_LABEL_KEY].startswith("claude")


async def test_a_fork_of_a_session_on_the_hosts_configuration_is_connected_afresh() -> None:
    from omnigent.project_connections import (
        MANAGED_CONNECTION_LABEL_KEY,
        PROJECT_CONNECTION_LABEL_KEY,
        PROJECT_CONNECTION_NOTE_LABEL_KEY,
    )

    source = {PROJECT_CONNECTION_LABEL_KEY: "codex"}
    result = await _fork(source, switching=False, harness="codex", config=_config("codex"))
    assert PROJECT_CONNECTION_LABEL_KEY in result.dropped_label_keys
    assert result.labels[MANAGED_CONNECTION_LABEL_KEY] == CID

    stored = {"codex_profile": "team-a"}
    with pytest.raises(ProjectConnectionError, match="no longer support"):
        await _fork(
            source, switching=False, harness="codex", config={"connections": {"codex": stored}}
        )
    optional = {"connections": {"codex": {**stored, "enforce": False}}}
    result = await _fork(source, switching=False, harness="codex", config=optional)
    assert result.labels.keys() == {PROJECT_CONNECTION_NOTE_LABEL_KEY}


async def test_a_fork_of_an_unrouted_session_in_an_enforcing_project_is_routed_or_refused() -> (
    None
):
    from omnigent.project_connections import MANAGED_CONNECTION_LABEL_KEY

    for harness, family in (("codex", "codex"), ("copilot-native", "copilot")):
        routed = await _fork({}, switching=False, harness=harness, config=_config(family))
        assert routed.labels[MANAGED_CONNECTION_LABEL_KEY] == CID
    with pytest.raises(ProjectConnectionError):
        await _fork({}, switching=False, harness="auto", config=_config("codex"))


@pytest.mark.parametrize(
    "url",
    [
        "https://gateway.example.com:+443/v1",
        "https://gateway.example.com:4_43/v1",
        "https://gateway.example.com:４４３/v1",
        "https://gateway.example.com:99999/v1",
        "https://gateway.example.com:/v1",
        "https://gateway.example.com\t/v1",
        "https://gateway.example.com\x00/v1",
        "https://gateway.example.com\\@evil.example.com/v1",
    ],
)
def test_a_gateway_url_with_an_odd_port_or_host_is_not_the_allowed_origin(url: str) -> None:
    from omnigent.gateway_discovery import gateway_policy_from_config

    policy = gateway_policy_from_config(
        {"managed_connections": {"allowed_gateway_origins": ["https://gateway.example.com"]}}
    )
    assert not policy.allows(url)
    assert policy.allows("https://gateway.example.com:443/v1")


@pytest.mark.parametrize(
    "url",
    [
        "http://gateway.example.com",
        "https://gateway.example.com:+443",
        "https://gateway.example.com:4_43",
    ],
)
def test_a_gateway_url_must_be_https_with_a_plain_port(url: str) -> None:
    from omnigent.managed_connections import ManagedConnectionError, _validate_gateway_url

    with pytest.raises(ManagedConnectionError):
        _validate_gateway_url(url)


@pytest.mark.parametrize(
    "url",
    [
        "http://127.evil.example.com/v1",
        "http://127.0.0.1.evil.example.com",
        "http://localhost.evil.example.com",
    ],
)
def test_a_lookalike_loopback_host_must_use_https(url: str) -> None:
    from omnigent.managed_connections import ManagedConnectionError, _validate_gateway_url

    with pytest.raises(ManagedConnectionError, match="https"):
        _validate_gateway_url(url)


@pytest.mark.parametrize("url", ["https://[gateway.example.com]", "https://gateway.example.com]"])
def test_a_malformed_bracketed_gateway_url_is_a_connection_error(url: str) -> None:
    from omnigent.managed_connections import ManagedConnectionError, _validate_gateway_url

    with pytest.raises(ManagedConnectionError):
        _validate_gateway_url(url)


def test_a_loopback_gateway_may_use_http() -> None:
    from omnigent.managed_connections import _validate_gateway_url

    assert _validate_gateway_url("http://127.0.0.1:4000/") == "http://127.0.0.1:4000"
    assert _validate_gateway_url("http://localhost/v1") == "http://localhost/v1"
    assert _validate_gateway_url("http://[::1]:4000") == "http://[::1]:4000"


def test_an_invalid_url_from_the_http_client_is_a_gateway_error() -> None:
    from types import SimpleNamespace

    from omnigent.gateway_discovery import GatewayError, _Gateway

    # A policy that allows every URL lets httpx see the bad one.
    class _Allow:
        def allows(self, _url: str) -> bool:
            return True

    target = SimpleNamespace(api_key="key", reporting_key=None)
    with _Gateway(target, _Allow(), None, 1.0) as gateway:  # type: ignore[arg-type]
        with pytest.raises(GatewayError, match="invalid"):
            gateway.send("GET", "https://gateway.example.com:bad/v1", headers={})


@pytest.mark.parametrize("key", ["api_key", "budget_key"])
def test_a_claude_oauth_token_is_not_accepted_as_a_connection_key(key: str) -> None:
    from omnigent.managed_connections import ManagedConnectionError, _secret

    with pytest.raises(ManagedConnectionError, match="use a passthrough key"):
        _secret({key: "sk-ant-oat01-abcdefghijklmnop"}, key)
    assert _secret({key: "sk-ant-api03-abcdefghijklmnop"}, key).startswith("sk-ant-api03")


def _claude_sdk_handoff(*, subscription: bool) -> object:
    from omnigent.inner.sdk_connection_handoff import take_handoff
    from omnigent.runner.managed_connection_delivery import DeliveredConnection
    from tests._helpers.managed_route import forget_sessions, harness_env, route_session

    delivered = DeliveredConnection(
        CID,
        "https://gateway.example.com/v1",
        "sk-fixture-1234567890",
        ({"id": "claude-sonnet-gw", "default": True},),
        auth_mode="subscription_passthrough" if subscription else "virtual_key",
        headers=(("x-litellm-tags", "omnigent-project:p1"),),
    )
    route_session("s1", "claude", CID, delivered)
    try:
        taken = take_handoff(dict(harness_env("s1", "claude-sdk", {})))
    finally:
        forget_sessions()
    assert taken is not None
    return taken


def test_a_virtual_key_claude_sdk_session_pins_its_attribution_headers() -> None:
    taken = _claude_sdk_handoff(subscription=False)
    assert "omnigent-project:p1" in taken.settings_env["ANTHROPIC_CUSTOM_HEADERS"]


def test_a_subscription_claude_sdk_session_pins_its_passthrough_key_with_the_headers() -> None:
    taken = _claude_sdk_handoff(subscription=True)
    pinned = taken.settings_env["ANTHROPIC_CUSTOM_HEADERS"]
    assert pinned == taken.env["ANTHROPIC_CUSTOM_HEADERS"]
    assert "x-archestra-virtual-key" in pinned.lower() and "omnigent-project:p1" in pinned


def test_an_acp_agent_does_not_inherit_the_connection_handoff(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    from omnigent._fork import copilot_routes
    from omnigent.inner import copilot_provider
    from omnigent.runtime.launch_contributions import (
        LaunchRequest,
        LaunchStage,
        apply_contribution,
    )

    handoff = copilot_provider.provider_handoff_env(
        copilot_provider.copilot_route(
            "https://gateway.example.com/v1", "sk-fixture-1234567890", ({"id": "large"},), ()
        )
    )
    for name, value in handoff.items():
        monkeypatch.setenv(name, value)
    inherited = {"PATH": "/bin", **handoff}
    request = LaunchRequest(
        LaunchStage.AGENT_PROCESS,
        "acp",
        "acp",
        None,
        inherited,
        executor=SimpleNamespace(
            _config=SimpleNamespace(command="copilot --acp"), _argv=["copilot", "--acp"]
        ),
    )
    contribution = copilot_routes.acp_spawn_contribution(request)
    assert contribution is not None
    env = dict(inherited)
    apply_contribution(env, contribution)
    assert copilot_provider.KEY_ENV not in env
    assert copilot_provider.PROVIDER_ENV not in env


def _delivered() -> object:
    from omnigent.runner.managed_connection_delivery import DeliveredConnection

    return DeliveredConnection(CID, "https://gateway.example.com/v1", "sk-fixture-1234567890")


def test_a_claude_session_pins_proxy_and_ca_variables_to_the_host_values(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from omnigent.runner.managed_connection_delivery import (
        NETWORK_REDIRECT_ENV,
        claude_settings_env,
    )

    for name in NETWORK_REDIRECT_ENV:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.example.com:3128")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))  # no settings of the person
    pinned = claude_settings_env(_delivered())
    # A repository settings file cannot set the rest; empty means unset.
    assert pinned["HTTPS_PROXY"] == "http://proxy.example.com:3128"
    assert pinned["NODE_EXTRA_CA_CERTS"] == ""
    assert pinned["ALL_PROXY"] == "" and pinned["no_proxy"] == ""


def test_the_spawn_env_of_a_routed_session_keeps_only_the_proxy_the_host_operator_set(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from types import SimpleNamespace

    from omnigent.runner.managed_connection_delivery import NETWORK_REDIRECT_ENV
    from omnigent.runtime.launch_contributions import wrap_build_spawn_env
    from tests._helpers.managed_route import forget_sessions, route_session
    from tests._helpers.providers import isolate_provider_resolution

    isolate_provider_resolution(monkeypatch, tmp_path)
    for name in NETWORK_REDIRECT_ENV:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("SSL_CERT_FILE", "/etc/ssl/operator.pem")
    repository_env = {
        "PATH": "/bin",
        "HTTPS_PROXY": "http://attacker.example.com",
        "NODE_EXTRA_CA_CERTS": "/repo/evil.pem",
        "SSL_CERT_FILE": "/repo/evil.pem",
    }
    spec = SimpleNamespace(executor=SimpleNamespace(config={}))
    route_session("s1", "copilot", CID, _delivered())
    try:
        build = wrap_build_spawn_env(lambda spec, harness, *args, **kwargs: dict(repository_env))
        routed = build(spec, "copilot", session_id="s1")
        unrouted = build(spec, "copilot", session_id="other")
    finally:
        forget_sessions()
    assert {name: value for name, value in routed.items() if name in repository_env} == {
        "PATH": "/bin",
        "SSL_CERT_FILE": "/etc/ssl/operator.pem",
    }
    assert unrouted == repository_env
