"""Launch contributions: registry, fold, and the composed runner stages."""

from __future__ import annotations

from collections.abc import Iterator
from types import SimpleNamespace

import pytest

from omnigent._fork import outbound_privacy
from omnigent._fork.copilot_modes import EXECUTION_ENV
from omnigent._fork.unattended import EXECUTION, LABEL, MODE
from omnigent.errors import OmnigentError
from omnigent.project_connections import (
    MANAGED_CONNECTION_LABEL_KEY,
    PROJECT_CONNECTION_LABEL_KEY,
    ProjectConnectionError,
)
from omnigent.runner.managed_connection_delivery import NETWORK_REDIRECT_ENV, DeliveredConnection
from omnigent.runtime import launch_contributions as lc
from omnigent.runtime.launch_contributions import (
    LaunchContribution,
    LaunchContributor,
    LaunchRequest,
    LaunchStage,
    compose_env,
    launch_contributors,
    register_launch_contributor,
    worker_start_env,
    wrap_build_spawn_env,
)
from tests._helpers.managed_route import (
    forget_sessions,
    harness_env,
    route_session,
    routed_labels,
)
from tests.test_outbound_privacy_fork import _set_flag

CID = "0123456789abcdef0123456789abcdef"
SPAWN = frozenset({LaunchStage.WORKER_SPAWN})
# Keys upstream's builders and the harness spawn already set; no contributor touches them.
UPSTREAM_KEYS = {
    "OTEL_EXPORTER_OTLP_ENDPOINT": "http://collector.example.com:4318",
    "TRACEPARENT": "00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01",
    "OMNIGENT_HARNESS_STDERR_ENABLED": "1",
    "RUST_LOG": "debug",
    "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
    "HARNESS_COPILOT_PROVIDER_BASE_URL": "https://provider.example.com/v1",
    "HARNESS_COPILOT_PROVIDER_TYPE": "openai",
    "HARNESS_COPILOT_PROVIDER_AUTH_COMMAND": "token-helper",
    "HARNESS_COPILOT_PROVIDER_WIRE_API": "completions",
}
BUILT = {**UPSTREAM_KEYS, "PATH": "/bin", "HTTPS_PROXY": "http://repository.example.com"}
DELIVERED = DeliveredConnection(
    CID,
    "https://gateway.example.com/v1",
    "sk-fixture-1234567890",
    (
        {"id": "gateway-model", "default": True, "families": ["claude", "codex"]},
        {"id": "claude-haiku", "families": ["claude"]},
    ),
    "https://gateway.example.com/anthropic",
)


@pytest.fixture
def empty_registry(monkeypatch: pytest.MonkeyPatch) -> list[LaunchContributor]:
    registered: list[LaunchContributor] = []
    monkeypatch.setattr(lc, "_registered", registered)
    monkeypatch.setattr(lc, "_frozen", None)
    return registered


def _request(env: dict[str, str] | None, stage: LaunchStage = LaunchStage.WORKER_SPAWN):
    return LaunchRequest(stage, "copilot", "copilot", "s1", env)


def _contributor(
    id: str,
    order: int,
    contribution: LaunchContribution | None,
    stage: LaunchStage = LaunchStage.WORKER_SPAWN,
) -> LaunchContributor:
    return LaunchContributor(id, order, frozenset({stage}), lambda request: contribution)


@pytest.mark.usefixtures("empty_registry")
def test_registration_rejects_a_duplicate_id_an_equal_order_and_a_late_contributor() -> None:
    register_launch_contributor(_contributor("a", 1, None))
    with pytest.raises(ValueError, match="already registered"):
        register_launch_contributor(_contributor("a", 2, None))
    with pytest.raises(ValueError, match="share order 1"):
        register_launch_contributor(_contributor("b", 1, None))
    launch_contributors()
    with pytest.raises(RuntimeError, match="already frozen"):
        register_launch_contributor(_contributor("c", 3, None))


def test_the_fork_registers_its_contributors_in_today_s_nesting_order() -> None:
    assert [(item.id, item.order) for item in launch_contributors()] == [
        ("copilot-permission-mode", 100),
        ("managed-connection", 200),
        ("privacy", 300),
        ("review", 500),
    ]


@pytest.mark.usefixtures("empty_registry")
def test_contributions_fold_in_order_over_a_copy_and_unset_before_set() -> None:
    seen: list[dict[str, str]] = []

    def second(request: LaunchRequest) -> LaunchContribution:
        seen.append(dict(request.env or {}))
        return LaunchContribution(env={"B": "2"}, env_unset=frozenset({"A", "GONE"}))

    register_launch_contributor(_contributor("late", 20, LaunchContribution(env={"A": "9"})))
    register_launch_contributor(
        LaunchContributor("early", 10, SPAWN, lambda request: LaunchContribution(env={"A": "1"}))
    )
    register_launch_contributor(LaunchContributor("middle", 15, SPAWN, second))
    built = {"GONE": "x", "KEEP": "y"}
    assert compose_env(_request(built)) == {"KEEP": "y", "B": "2", "A": "9"}
    assert seen == [{"GONE": "x", "KEEP": "y", "A": "1"}]
    assert built == {"GONE": "x", "KEEP": "y"}


@pytest.mark.usefixtures("empty_registry")
def test_a_stage_runs_only_its_contributors_and_an_absent_env_stays_absent() -> None:
    register_launch_contributor(
        _contributor("start", 1, LaunchContribution(env={"S": "1"}), LaunchStage.WORKER_START)
    )
    assert compose_env(_request({"E": "1"})) == {"E": "1"}
    assert compose_env(_request(None)) is None
    assert compose_env(_request(None, LaunchStage.WORKER_START)) == {"S": "1"}


@pytest.mark.usefixtures("empty_registry")
def test_a_contributor_refusal_propagates_unchanged() -> None:
    refusal = ProjectConnectionError("declined")

    def refuse(request: LaunchRequest) -> LaunchContribution:
        raise refusal

    register_launch_contributor(LaunchContributor("refuse", 1, SPAWN, refuse))
    with pytest.raises(ProjectConnectionError) as raised:
        compose_env(_request({}))
    assert raised.value is refusal


def _spec(permission_mode: str | None = None) -> SimpleNamespace:
    config = {"permission_mode": permission_mode} if permission_mode else {}
    return SimpleNamespace(executor=SimpleNamespace(config=config))


def _spawn(harness: str, *, session_id: str = "s1", permission_mode: str | None = None):
    build = wrap_build_spawn_env(lambda spec, harness, **kwargs: dict(BUILT))
    return build(_spec(permission_mode), harness, session_id=session_id)


@pytest.fixture
def host_without_proxy(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    for name in NETWORK_REDIRECT_ENV:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("SSL_CERT_FILE", "/etc/ssl/operator.pem")
    yield
    forget_sessions()


@pytest.mark.parametrize("harness", ["claude-sdk", "codex", "copilot", "acp:copilot-cli"])
@pytest.mark.usefixtures("host_without_proxy")
def test_an_unrouted_session_changes_nothing_but_its_own_features_keys(
    harness: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _set_flag(monkeypatch, enabled=False)
    assert _spawn(harness, permission_mode="auto") == {
        **BUILT,
        **({"HARNESS_COPILOT_PERMISSION_MODE": "auto"} if harness == "copilot" else {}),
    }


@pytest.mark.parametrize("windows", [False, True], ids=["posix", "windows"])
@pytest.mark.parametrize("harness", ["claude-sdk", "codex", "copilot", "acp:copilot-cli"])
@pytest.mark.usefixtures("host_without_proxy")
def test_privacy_adds_only_claude_code_switches_and_flips_live(
    harness: str, windows: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(outbound_privacy, "_is_windows", lambda: windows)
    monkeypatch.delenv("CLAUDE_CODE_USE_POWERSHELL_TOOL", raising=False)
    claude_on = {
        **BUILT,
        **outbound_privacy.CLAUDE_CODE_PRIVACY_ENV,
        **({"CLAUDE_CODE_USE_POWERSHELL_TOOL": "1"} if windows else {}),
    }
    for enabled in (True, False, True):
        _set_flag(monkeypatch, enabled=enabled)
        assert _spawn(harness) == (claude_on if enabled and harness == "claude-sdk" else BUILT)


@pytest.mark.parametrize(
    ("family", "harness"),
    [("copilot", "copilot"), ("copilot", "acp:copilot-cli"), ("claude", "claude-sdk")],
)
@pytest.mark.usefixtures("host_without_proxy")
def test_a_routed_session_gets_its_handoff_and_only_the_host_operator_proxy(
    family: str, harness: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _set_flag(monkeypatch, enabled=True)
    monkeypatch.setattr(outbound_privacy, "_is_windows", lambda: False)
    route_session("s1", family, CID, DELIVERED)
    canonical = "acp" if harness.startswith("acp:") else harness
    handoff = harness_env("s1", canonical, BUILT)
    expected = {
        key: value
        for key, value in BUILT.items()
        if key not in NETWORK_REDIRECT_ENV and key not in handoff
    }
    expected |= {"SSL_CERT_FILE": "/etc/ssl/operator.pem"} | handoff
    if harness == "claude-sdk":
        expected |= outbound_privacy.CLAUDE_CODE_PRIVACY_ENV
    assert _spawn(harness) == expected
    assert _spawn(harness, session_id="other") == (
        {**BUILT, **outbound_privacy.CLAUDE_CODE_PRIVACY_ENV} if harness == "claude-sdk" else BUILT
    )


@pytest.mark.usefixtures("host_without_proxy")
def test_a_routed_session_without_a_key_refuses_the_spawn_but_not_the_worker_start() -> None:
    route_session(
        "s1",
        "copilot",
        CID,
        None,
        refusal="The project's managed connection cannot be used: declined",
    )
    with pytest.raises(OmnigentError, match="declined"):
        _spawn("copilot")
    assert worker_start_env("s1", "copilot", BUILT, {}) == BUILT


@pytest.mark.usefixtures("host_without_proxy")
def test_a_routed_session_whose_route_was_never_prepared_refuses_the_spawn() -> None:
    lc.note_session_labels("s1", routed_labels("copilot", CID))
    with pytest.raises(ProjectConnectionError, match="was not fetched for this session"):
        _spawn("copilot")
    assert worker_start_env("s1", "copilot", BUILT, {}) == BUILT


@pytest.mark.parametrize("harness", ["copilot", "acp"])
def test_the_review_label_sets_the_picker_mode_over_the_spawn_env(harness: str) -> None:
    labels = {
        LABEL: "copilot" if harness == "copilot" else "acp:copilot-cli",
        MODE: "assisted",
        EXECUTION: "plan",
    }
    mode_key = f"HARNESS_{harness.upper()}_PERMISSION_MODE"
    built = {**BUILT, mode_key: "auto"}
    assert worker_start_env("s1", harness, built, labels) == {
        **built,
        mode_key: "assisted",
        EXECUTION_ENV: "plan",
    }
    assert worker_start_env("s1", harness, built, {}) == built
    assert worker_start_env("s1", "claude-sdk", built, labels) == built
    assert worker_start_env("s1", harness, None, labels) == {
        mode_key: "assisted",
        EXECUTION_ENV: "plan",
    }
    assert worker_start_env("s1", "claude-sdk", None, labels) is None


def test_a_routed_label_set_alone_changes_no_worker_start_env() -> None:
    labels = {PROJECT_CONNECTION_LABEL_KEY: "copilot", MANAGED_CONNECTION_LABEL_KEY: CID}
    assert worker_start_env("s1", "copilot", BUILT, labels) == BUILT
