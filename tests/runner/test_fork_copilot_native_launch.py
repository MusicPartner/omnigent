"""What fork features add to a native Copilot launch and to its capability row.

The launches run upstream's own ``_auto_create_copilot_terminal`` and the real resource
registry; only the server's HTTP answers and the terminal behind the registry are fake.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from contextlib import nullcontext
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from omnigent import harness_plugins
from omnigent._fork import (
    copilot_native_hook_watch,
    copilot_native_launch,
    copilot_native_modes,
    copilot_native_policy,
    project_connection_enforce,
)
from omnigent._fork.copilot_modes import EXECUTION, LABEL, MODE
from omnigent._fork.copilot_native_approvals import hooks_of
from omnigent._fork.copilot_native_modes import Modes
from omnigent.errors import OmnigentError
from omnigent.harness_capabilities import Elicitation, ForkHistory
from omnigent.harnesses.copilot_native import bridge, main
from omnigent.inner import terminal
from omnigent.inner.copilot_cli_agent import COPILOT_PRIVACY_ENV
from omnigent.inner.datamodel import TerminalEnvSpec
from omnigent.inner.native_attachments import attachment_cache_dir
from omnigent.project_connections import ProjectConnectionError
from omnigent.runner.native import orchestration
from omnigent.runner.resource_registry import (
    CLAUDE_NATIVE_TERMINAL_ROLE,
    CODEX_NATIVE_TERMINAL_ROLE,
    SessionResourceRegistry,
)
from omnigent.runtime import launch_contributions as lc
from omnigent.runtime.launch_contributions import (
    LaunchContribution,
    LaunchContributor,
    LaunchRequest,
    LaunchStage,
    compose_native,
)
from omnigent.server.routes._sessions import common
from omnigent.server.routes.harnesses import create_harnesses_router
from omnigent.spec.types import AgentSpec
from tests._helpers.managed_route import forget_sessions
from tests.runner.test_copilot_native_policy_launch_fork import (
    CommentRelays,
    stub_copilot_version,
)
from tests.test_outbound_privacy_fork import _set_flag

SESSION = "conv_copilot"
CLEARED = ["COPILOT_ALLOW_ALL", "COPILOT_ASSISTED_APPROVAL"]
NATIVE_SESSION = frozenset({LaunchStage.NATIVE_SESSION})


class _StopAtLaunchError(RuntimeError):
    """The terminal registry was reached."""


def _registry() -> tuple[SessionResourceRegistry, AsyncMock]:
    launch = AsyncMock(side_effect=_StopAtLaunchError())
    return SessionResourceRegistry(terminal_registry=Mock(launch=launch)), launch


@pytest.fixture
def start(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[Callable[..., Any]]:
    """Start native Copilot for a stored session; returns the terminal spec it launched.

    *answers* maps a server path to its JSON, a status or a transport error; every other path
    answers with the session.
    """
    monkeypatch.setattr(bridge, "_BRIDGE_ROOT", tmp_path / "bridge")
    # Windows reports no owner-only mode bits; the check is upstream's and not under test.
    monkeypatch.setattr(bridge, "_is_owner_only", lambda path: True)
    monkeypatch.setattr(main, "resolve_copilot_executable", lambda: "copilot")
    monkeypatch.setattr("omnigent.runner._entry._make_auth_token_factory", lambda **_: None)
    monkeypatch.setenv("COPILOT_HOME", str(tmp_path / "copilot"))
    monkeypatch.setenv("OMNIGENT_RUNNER_WORKSPACE", str(tmp_path))
    monkeypatch.setenv("RUNNER_SERVER_URL", "http://server.example.com")
    _set_flag(monkeypatch, enabled=False)
    stub_copilot_version(monkeypatch)
    relays = CommentRelays()

    async def run(
        *,
        labels: dict[str, str] | None = None,
        launch_args: list[str] | None = None,
        agent_spec: AgentSpec | None = None,
        answers: Mapping[str, Any] | None = None,
        **session: Any,
    ) -> TerminalEnvSpec:
        stored = {"labels": labels or {}, "terminal_launch_args": launch_args, **session}
        registry, launch = _registry()

        def answer(request: httpx.Request) -> httpx.Response:
            found = (answers or {}).get(request.url.path, stored)
            if isinstance(found, Exception):
                raise found
            if isinstance(found, int):
                return httpx.Response(found)
            return httpx.Response(200, json=found)

        async with httpx.AsyncClient(
            transport=httpx.MockTransport(answer), base_url="http://server.example.com"
        ) as client:
            try:
                await orchestration._auto_create_copilot_terminal(
                    SESSION,
                    registry,
                    Mock(),
                    server_client=client,
                    agent_spec=agent_spec,
                    ensure_comment_relay=relays.ensure_for(client),
                )
            except _StopAtLaunchError:
                return launch.await_args.kwargs["spec"]
            except Exception:
                launch.assert_not_awaited()
                raise
        raise AssertionError("the launch did not reach the terminal registry")

    yield run
    relays.close()
    forget_sessions()
    project_connection_enforce._last_known.clear()


@pytest.fixture
def contribute(monkeypatch: pytest.MonkeyPatch) -> Callable[..., None]:
    """Add one contributor after the fork's own, for this test only."""

    def add(contribution: Callable[[LaunchRequest], LaunchContribution | None]) -> None:
        extra = LaunchContributor("test", 10_000, NATIVE_SESSION, contribution)
        monkeypatch.setattr(lc, "_frozen", (*lc.launch_contributors(), extra))

    return add


async def test_a_contributors_env_unset_names_and_args_reach_the_terminal(
    start: Callable[..., Any], contribute: Callable[..., None], tmp_path: Path
) -> None:
    seen: list[LaunchRequest] = []

    def contribution(request: LaunchRequest) -> LaunchContribution:
        seen.append(request)
        return LaunchContribution(
            # A name the seam clears first: what a later contributor sets must survive.
            env={"ADDED": "1", "COPILOT_ALLOW_ALL": "false"},
            env_unset=frozenset({"DROPPED"}),
            args=("--first", "value"),
        )

    contribute(contribution)
    spec = await start(launch_args=["--model", "gpt-5-mini"])

    assert (seen[0].harness, seen[0].session_id) == ("copilot-native", SESSION)
    assert seen[0].args == tuple(spec.args[: len(seen[0].args)])
    assert spec.args[:2] == ["--model", "gpt-5-mini"]
    files = attachment_cache_dir(bridge.bridge_dir_for_session_id(SESSION))
    added = ["--add-dir", str(files), "--first", "value"]
    # The arguments name no folder, so the policy hook starts Copilot in the workspace.
    assert spec.args[len(seen[0].args) :] == [*added, "-C", str(tmp_path.resolve())]
    assert (spec.env["ADDED"], spec.env["COPILOT_ALLOW_ALL"]) == ("1", "false")
    assert spec.env_unset == ["COPILOT_ASSISTED_APPROVAL", "DROPPED"]


async def test_the_hosts_own_arguments_come_before_the_sessions(
    start: Callable[..., Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """As for Claude Code: the person's config file gives the base, never the project's."""
    home = tmp_path / "config-home"
    home.mkdir()
    monkeypatch.setenv("OMNIGENT_CONFIG_HOME", str(home))
    (home / "config.yaml").write_text("harness: {copilot-native: {args: [--model, filed]}}\n")
    project = tmp_path / ".omnigent"
    project.mkdir()
    (project / "config.yaml").write_text("harness: {copilot-native: {args: [--yolo]}}\n")

    spec = await start(launch_args=["--banner"], model_override="picked")

    assert spec.args[:3] == ["--model", "filed", "--banner"]
    assert "picked" not in spec.args
    assert "--yolo" not in spec.args


@pytest.mark.parametrize("inited", [True, False], ids=["older-init", "no-init"])
async def test_contributors_see_the_labels_the_server_has_at_each_launch(
    inited: bool, start: Callable[..., Any], contribute: Callable[..., None]
) -> None:
    seen: list[Any] = []
    contribute(lambda request: seen.append(request.labels))
    if inited:
        lc.note_session_labels(SESSION, {"team": "init"})
    for stored in ("first", "relaunch"):
        await start(labels={"team": stored})
    assert seen == [{"team": "first"}, {"team": "relaunch"}]


def test_a_value_a_contributor_sets_is_never_removed_from_the_pane(
    contribute: Callable[..., None],
) -> None:
    """The pane removes names last, on Windows in every letter case."""
    contribute(
        lambda request: LaunchContribution(
            env={"PROVIDER_KEY": "new"}, env_unset=frozenset({"provider_key", "OLD"})
        )
    )
    token = copilot_native_launch.current_launch.set(copilot_native_launch.NativeLaunch({}))
    try:
        spec = copilot_native_launch._composed(
            SESSION,
            TerminalEnvSpec(
                command="copilot",
                env={"PROVIDER_KEY": "old", "DROPPED": "1"},
                env_unset=["PROVIDER_KEY", "DROPPED"],
            ),
        )
    finally:
        copilot_native_launch.current_launch.reset(token)
    pane = terminal.terminal_pane_environment(
        inherit_env=True, env=spec.env, env_unset=spec.env_unset
    )
    assert pane["PROVIDER_KEY"] == "new"
    assert "DROPPED" not in pane


async def test_a_keyword_that_upstream_adds_reaches_its_launch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(copilot_native_launch, "_preparations", [])
    monkeypatch.setattr(copilot_native_policy, "start_relay", AsyncMock())
    upstream = AsyncMock(return_value="view")
    module = Mock(_fetch_native_launch_snapshot=AsyncMock(return_value={}))
    create = copilot_native_launch._auto_create_copilot_terminal(upstream, module)

    assert await create(SESSION, "registry", "publish", server_client=None, added=1) == "view"
    assert upstream.await_args.kwargs["added"] == 1


async def test_a_refusing_contributor_stops_the_launch_with_its_own_error(
    start: Callable[..., Any], contribute: Callable[..., None]
) -> None:
    refusal = ProjectConnectionError("declined")
    contribute(Mock(side_effect=refusal))
    with pytest.raises(ProjectConnectionError) as raised:
        await start()
    assert raised.value is refusal


@pytest.mark.parametrize("privacy", [False, True])
async def test_every_launch_clears_blanket_approvals_and_privacy_adds_the_telemetry_switch(
    privacy: bool, start: Callable[..., Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    _set_flag(monkeypatch, enabled=privacy)
    spec = await start()
    assert spec.env_unset == CLEARED
    added = {name: spec.env[name] for name in COPILOT_PRIVACY_ENV if name in spec.env}
    assert added == (COPILOT_PRIVACY_ENV if privacy else {})


def _chosen(permission: str, execution: str) -> dict[str, str]:
    return {LABEL: "copilot-native", MODE: permission, EXECUTION: execution}


@pytest.mark.parametrize("execution", ["agent", "plan"])
async def test_every_launch_starts_in_the_mode_the_server_has_now(
    start: Callable[..., Any], monkeypatch: pytest.MonkeyPatch, execution: str
) -> None:
    stub_copilot_version(monkeypatch).return_value = "1.0.129"
    folder = bridge.bridge_dir_for_session_id(SESSION)
    # The second launch resumes a session whose loose mode was switched off meanwhile.
    for permission in ("allow-all", "manual"):
        spec = await start(labels=_chosen(permission, execution))
        mode = spec.args[spec.args.index("--mode") :][:4]
        shown = "plan" if execution == "plan" else "interactive"
        assert mode == ["--mode", shown, "-i", f"/permissions {permission}"]
        assert hooks_of(folder).modes == Modes(permission, execution)
        assert set(CLEARED) <= set(spec.env_unset)
    spec = await start()
    assert "--mode" not in spec.args and hooks_of(folder).modes is None


async def test_a_denial_of_copilots_own_is_refused_only_with_manual_approval(
    start: Callable[..., Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Copilot keeps to it as long as no card of ours can answer for it."""
    stub_copilot_version(monkeypatch).return_value = "1.0.129"
    denial = ["--deny-tool", "shell"]
    for permission in ("assisted", "allow-all"):
        spec = await start(labels=_chosen(permission, "agent"), launch_args=denial)
        assert spec.args[:2] == denial
    # The last start is that of a session whose loose mode was switched off meanwhile.
    with pytest.raises(OmnigentError, match="--deny-tool does not hold with manual approval"):
        await start(labels=_chosen("manual", "agent"), launch_args=denial)


async def test_a_mode_the_installed_copilot_does_not_know_is_refused(
    start: Callable[..., Any],
) -> None:
    with pytest.raises(OmnigentError, match=r"1\.0\.119 does not know .* allow-all"):
        await start(labels=_chosen("allow-all", "agent"))
    assert "--mode" not in (await start(labels=_chosen("manual", "agent"))).args


@pytest.mark.parametrize("confirmed", [True, False])
@pytest.mark.parametrize("running", [True, False])
async def test_a_terminal_whose_mode_is_not_confirmed_is_closed_before_any_message(
    monkeypatch: pytest.MonkeyPatch, running: bool, confirmed: bool
) -> None:
    spec = TerminalEnvSpec(command="copilot", args=["-i", "/permissions assisted"])
    folder = bridge.bridge_dir_for_session_id(SESSION)
    watches = copilot_native_hook_watch._watches
    monkeypatch.setitem(watches, folder, copilot_native_hook_watch._Watch([], set(), began=5.0))

    def check(*_args: object) -> TerminalEnvSpec:
        watches[folder] = copilot_native_hook_watch._Watch([], set(), began=9.0)
        return spec

    monkeypatch.setattr(copilot_native_policy, "_with_working_hooks", check)
    confirm = Mock(side_effect=None if confirmed else OmnigentError("not confirmed"))
    monkeypatch.setattr(copilot_native_modes, "confirm_modes", confirm)
    terminal = Mock(running=True, socket_path="socket", tmux_target="main")
    terminals = Mock()
    terminals.get.side_effect = [terminal if running else None, terminal]
    registry = Mock(terminal_registry=terminals, close_terminal=AsyncMock())
    launch = AsyncMock(return_value=Mock(id="t1"))
    with pytest.raises(OmnigentError) if not (running or confirmed) else nullcontext():
        await copilot_native_policy.launch_with_policies(
            launch, registry, SESSION, spec, _chosen("assisted", "agent")
        )
    # The locks that a running terminal wrote since its own start stay its own.
    assert copilot_native_hook_watch._watches[folder].began == (5.0 if running else 9.0)
    # A terminal that already ran keeps what the person set in it.
    assert confirm.called is not running
    assert registry.close_terminal.called is not (running or confirmed)


def test_the_web_learns_the_modes_of_every_copilot_and_gets_no_new_picker_row() -> None:
    app = FastAPI()
    app.include_router(create_harnesses_router(), prefix="/v1")
    rows = {row["id"]: row for row in TestClient(app).get("/v1/harnesses").json()["data"]}
    for harness in ("copilot", "copilot-native", "acp:copilot-cli"):
        capabilities = rows[harness]["capabilities"]
        assert capabilities["permission_modes"] == ["manual", "assisted", "allow-all"]
        assert capabilities["execution_modes"] == ["agent", "plan", "autopilot"]
        needed = "allow-all" if harness == "acp:copilot-cli" else None
        assert capabilities.get("autopilot_permission_mode") == needed
    assert "label" not in rows["copilot-native"]
    assert not any(
        "permission_modes" in rows[other].get("capabilities", {}) for other in ("codex",)
    )


async def test_each_start_takes_the_effort_saved_by_then(start: Callable[..., Any]) -> None:
    """A new chat, then the resume a stop, a restart or a new message ends in."""
    first = await start(reasoning_effort="low")
    copilot_session = first.args[first.args.index("--session-id") + 1]
    bridge.copilot_session_state_dir(copilot_session).mkdir(parents=True)

    resumed = await start(reasoning_effort="high", external_session_id=copilot_session)

    assert resumed.args[resumed.args.index("--resume") + 1] == copilot_session
    for spec, effort in ((first, "low"), (resumed, "high")):
        assert spec.args[spec.args.index("--reasoning-effort") + 1] == effort


@pytest.mark.parametrize("role", [CLAUDE_NATIVE_TERMINAL_ROLE, CODEX_NATIVE_TERMINAL_ROLE, None])
async def test_another_terminal_launches_exactly_as_it_was_built(role: str | None) -> None:
    registry, launch = _registry()
    spec = TerminalEnvSpec(command="agent", args=["--flag"], env={"A": "1"}, env_unset=["B"])
    with pytest.raises(_StopAtLaunchError):
        await registry.launch_required_terminal("s1", "agent", "main", spec, resource_role=role)
    launched = launch.await_args.kwargs["spec"]
    assert (launched.args, launched.env_unset) == (["--flag"], ["B"])
    assert launched.env == {"A": "1", **registry.client_surface_env("s1")}


@pytest.mark.parametrize("harness", ["claude-native", "codex-native"])
def test_claude_and_codex_sessions_get_nothing_new(
    harness: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _set_flag(monkeypatch, enabled=True)
    plan = compose_native(
        LaunchRequest(LaunchStage.NATIVE_SESSION, harness, harness, "s1", {"A": "1"}, labels={})
    )
    assert plan == lc.NativeLaunchPlan({"A": "1"})


def test_a_replaced_capability_reaches_the_harness_route_and_the_carry_history_sets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    declared = harness_plugins.harness_capabilities()["copilot-native"]
    assert declared.elicitation is Elicitation.HOOK
    assert "copilot-native" not in common._FORK_HISTORY_NATIVE_HARNESSES

    monkeypatch.setattr(copilot_native_launch, "_replaced_capabilities", {})
    copilot_native_launch.replace_capabilities(
        fork_history=ForkHistory.REBUILD, factory_role_mode="ask"
    )
    # Upstream gives native harnesses no picker row; with a label the row shows the change too.
    monkeypatch.setattr(harness_plugins, "harness_labels", lambda: {"copilot-native": "Copilot"})
    app = FastAPI()
    app.include_router(create_harnesses_router(), prefix="/v1")
    answer = TestClient(app).get("/v1/harnesses").json()

    assert answer["factory_role_modes"]["copilot-native"] == "ask"
    (row,) = [row for row in answer["data"] if row["id"] == "copilot-native"]
    assert row["label"] == "Copilot"
    assert row["capabilities"]["elicitation"] == "none"
    assert {"copilot-native", "native-copilot"} <= common._fork_history_harness_ids(
        ForkHistory.REBUILD
    )
