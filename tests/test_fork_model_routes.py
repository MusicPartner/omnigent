"""The provider and credential contract: route sources, a session's route and sign-in."""

from __future__ import annotations

import os
from collections.abc import Iterator, Mapping
from types import MappingProxyType
from typing import Any

import pytest

from omnigent import model_routes
from omnigent.inner import copilot_harness, copilot_provider
from omnigent.inner.copilot_provider import KEY_ENV, PROVIDER_ENV, copilot_route
from omnigent.model_routes import PreparedRoute, RouteRequest, SignInToken
from omnigent.onboarding import copilot_sign_in
from omnigent.onboarding.copilot_sign_in import COPILOT_SIGN_IN
from omnigent.runner.copilot_github_token import CopilotSignIn as StoredSignIn
from omnigent.runtime import launch_contributions
from omnigent.runtime.launch_contributions import (
    LaunchContribution,
    LaunchContributor,
    LaunchRequest,
    LaunchStage,
)

BASE_URL = "https://gateway.example.com/v1"
KEY = "sk-fixture-1234567890"


class _Source:
    def __init__(self, source_id: str, route: PreparedRoute | None) -> None:
        self.id = source_id
        self.route = route
        self.requests: list[RouteRequest] = []

    def merged_labels(
        self, _known: Mapping[str, str], new: Mapping[str, str]
    ) -> Mapping[str, str]:
        return new

    async def labels_at_turn(self, labels: Mapping[str, str], *_: object) -> Mapping[str, str]:
        return labels

    async def prepare(self, request: RouteRequest) -> PreparedRoute | None:
        self.requests.append(request)
        return self.route


@pytest.fixture
def sources(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[_Source]]:
    registered: list[_Source] = []
    monkeypatch.setattr(launch_contributions, "route_sources", lambda: tuple(registered))
    monkeypatch.setattr(launch_contributions, "_sessions", {})
    yield registered


def test_route_sources_register_once_and_only_before_the_first_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(model_routes, "_registered", [])
    monkeypatch.setattr(model_routes, "_frozen", None)
    first = _Source("first", None)
    model_routes.register_route_source(first)
    with pytest.raises(ValueError, match="already registered"):
        model_routes.register_route_source(_Source("first", None))
    assert model_routes.route_sources() == (first,)
    with pytest.raises(RuntimeError, match="frozen"):
        model_routes.register_route_source(_Source("second", None))


async def test_the_first_source_with_a_route_wins_and_sees_the_init_labels(
    sources: list[_Source], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RUNNER_SERVER_URL", "http://server.example.com")
    chosen = PreparedRoute("second", "copilot")
    declining, answering, unreached = (
        _Source("a", None),
        _Source("b", chosen),
        _Source("c", chosen),
    )
    sources += [declining, answering, unreached]
    launch_contributions.note_session_labels("s1", {"k": "v"})
    await launch_contributions.prepare_session("s1", "copilot")
    assert launch_contributions._sessions["s1"].route is chosen
    (request,) = answering.requests
    assert (request.session_id, request.harness, request.server_url) == (
        "s1",
        "copilot",
        "http://server.example.com",
    )
    assert request.labels == {"k": "v"}
    assert request.sign_in is model_routes.sign_in_adapter
    assert declining.requests == [request] and unreached.requests == []
    # A later init that no source routes drops the route.
    answering.route = unreached.route = None
    await launch_contributions.prepare_session("s1", "copilot")
    assert launch_contributions._sessions["s1"].route is None


async def test_a_session_the_runtime_never_saw_is_not_prepared(sources: list[_Source]) -> None:
    source = _Source("a", PreparedRoute("a", "copilot"))
    sources.append(source)
    await launch_contributions.prepare_session("unknown", "copilot")
    assert source.requests == []


def test_a_composition_sees_the_session_route_and_labels_until_it_is_forgotten(
    sources: list[_Source], monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[LaunchRequest] = []

    def contribute(request: LaunchRequest) -> LaunchContribution | None:
        seen.append(request)
        return None

    monkeypatch.setattr(
        launch_contributions,
        "launch_contributors",
        lambda: (LaunchContributor("probe", 1, frozenset(LaunchStage), contribute),),
    )
    route = PreparedRoute("a", "copilot")
    launch_contributions.note_session_labels("s1", {"k": "v"})
    launch_contributions._sessions["s1"].route = route

    def compose(session_id: str, labels: dict[str, str] | None = None) -> LaunchRequest:
        launch_contributions.compose_env(
            LaunchRequest(
                LaunchStage.WORKER_SPAWN, "copilot", "copilot", session_id, {}, labels=labels
            )
        )
        return seen[-1]

    assert (compose("s1").route, compose("s1").labels) == (route, {"k": "v"})
    # The worker start passes its own labels.
    assert compose("s1", {"own": "1"}).labels == {"own": "1"}
    assert (compose("other").route, compose("other").labels) == (None, None)
    launch_contributions.forget_session("s1")
    assert compose("s1").route is None


def test_a_sessions_labels_are_a_read_only_copy() -> None:
    labels = {"k": "v"}
    launch_contributions.note_session_labels("s1", labels)
    try:
        stored = launch_contributions._sessions["s1"].labels
        labels["k"] = "changed"
        assert stored == {"k": "v"} and isinstance(stored, MappingProxyType)
    finally:
        launch_contributions.forget_session("s1")


def test_the_copilot_sign_in_adapter_is_declared_by_the_built_in_contribution() -> None:
    assert model_routes.sign_in_adapter("copilot") is COPILOT_SIGN_IN
    assert model_routes.sign_in_adapter("claude") is None


@pytest.mark.parametrize(
    ("host", "token"),
    [(None, "gho_stored"), ("github.com", "gho_stored"), ("acme.ghe.com", None)],
)
def test_the_copilot_token_is_the_github_com_sign_in_of_this_host(
    host: str | None, token: str | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        copilot_sign_in,
        "find_copilot_sign_in",
        lambda *a, **k: StoredSignIn("apps.json", "gho_stored", "octo"),
    )
    found = COPILOT_SIGN_IN.token(host=host)
    assert (found.token if found else None) == token
    if found:
        assert found == SignInToken("gho_stored", "github.com", "vendor-login", "octo")
        assert "gho_stored" not in repr(found)


def test_no_copilot_sign_in_file_means_no_token(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(copilot_sign_in, "find_copilot_sign_in", lambda *a, **k: None)
    assert COPILOT_SIGN_IN.token() is None


@pytest.mark.parametrize("present", [True, False])
def test_the_copilot_sign_in_is_present_when_copilot_login_recorded_a_user(
    present: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[str | None] = []
    monkeypatch.setattr(
        copilot_sign_in,
        "copilot_cli_login_present",
        lambda host=None: asked.append(host) or present,
    )
    assert COPILOT_SIGN_IN.present(host="acme.ghe.com") is present
    assert asked == ["acme.ghe.com"]


def test_a_connection_is_a_gateway_provider_with_one_openai_family() -> None:
    route = copilot_route(
        BASE_URL,
        KEY,
        ({"id": "small"}, {"id": "large", "default": True, "vision": True}, {"id": "small"}),
        (("X-Session", "s1"), ("X-Passthrough", "passthrough-fixture")),
    )
    assert route.provider is not None and route.provider.kind == "gateway"
    (family,) = route.provider.families.values()
    assert (family.base_url, family.api_key, family.default_model) == (BASE_URL, KEY, "large")
    assert list(route.models) == ["small", "large"] and route.models["large"].vision
    assert KEY not in repr(route) and "passthrough-fixture" not in repr(route)


# A route the runner hands over outranks what the host's setup chose for the harness.
@pytest.mark.parametrize(
    "competing",
    [
        pytest.param({"HARNESS_COPILOT_GATEWAY": "true"}, id="setup-backend-gateway"),
        pytest.param(
            {
                "HARNESS_COPILOT_PROVIDER_BASE_URL": "https://llm.example.com/v1",
                "HARNESS_COPILOT_PROVIDER_TYPE": "openai",
                "HARNESS_COPILOT_PROVIDER_AUTH_COMMAND": "printf fixture-key",
            },
            id="setup-default-provider",
        ),
        pytest.param({"HARNESS_COPILOT_GITHUB_TOKEN": "gho_stored"}, id="stored-token"),
    ],
)
def test_a_managed_route_outranks_the_gateway_provider_and_stored_token(
    competing: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    route = copilot_route(BASE_URL, KEY, ({"id": "large", "default": True},))
    monkeypatch.setattr(
        "omnigent.inner.copilot_executor._ambient_github_token", lambda host=None: None
    )
    for name, value in {**copilot_provider.provider_handoff_env(route), **competing}.items():
        monkeypatch.setenv(name, value)
    executor: Any = copilot_provider.wrap_build_copilot_executor(
        copilot_harness._build_copilot_executor
    )()
    assert (executor._gateway, executor._provider) == (None, None)
    assert executor._managed_provider.models == route.models
    assert executor._github_token == competing.get("HARNESS_COPILOT_GITHUB_TOKEN")
    assert KEY_ENV not in os.environ and PROVIDER_ENV not in os.environ


async def test_a_turn_asks_again_for_a_route_that_was_refused_at_init(
    sources: list[_Source],
) -> None:
    source = _Source("a", PreparedRoute("a", "copilot", refusal="no owner yet"))
    sources.append(source)
    launch_contributions.note_session_labels("s1", {})
    await launch_contributions.prepare_session("s1", "copilot")

    source.route = answered = PreparedRoute("a", "copilot")
    await launch_contributions.session_route_ready("s1", "copilot", None, {})
    await launch_contributions.session_route_ready("s1", "copilot", None, {})

    assert launch_contributions._sessions["s1"].route is answered
    assert len(source.requests) == 2  # a delivered route is kept
