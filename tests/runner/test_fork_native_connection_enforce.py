"""A native Claude or Codex start in a project that enforces a connection, on the runner.

The runner's own launch adapter and session loaders run; the terminal behind them and the
server's HTTP answers are fake.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import httpx
import pytest

from omnigent._fork import (
    launch_notes,
    omnigent_server_names,
    project_connection_enforce,
    project_connection_runner,
)
from omnigent.harnesses.claude_native import bridge as claude_bridge
from omnigent.harnesses.codex_native import bridge as codex_bridge
from omnigent.project_connections import ENFORCED_FAMILIES_LABEL_KEY, ProjectConnectionError
from omnigent.runner.native import orchestration
from omnigent.runner.session_init_protocol import (
    SESSION_INIT_PROTOCOL_VERSION,
    RunnerSessionInitEnvelope,
    RunnerSessionInitSnapshot,
)
from omnigent.spec.types import AgentSpec, ApiKeyAuth, ExecutorSpec
from omnigent.stores.conversation_store import (
    FORK_CARRY_HISTORY_LABEL_KEY,
    FORK_SOURCE_LABEL_KEY,
)
from tests._helpers.managed_route import routed_labels

SESSION = "conv_native"
FAMILIES = ("claude", "codex")
FILED = {"project_id": "p1"}
CHILD = {"parent_session_id": "conv_parent"}
PARENT = "/v1/sessions/conv_parent"
PROJECT = "/v1/projects/p1"
ON = {"/v1/info": {"features": {"project_connections": True}}}
OFF = {"/v1/info": {"features": {"project_connections": False}}}
WITHOUT = "requires its {family} connection, and this session doesn't use it"
UNREAD = "could not check the project's {family} connection"
UNREAD_SESSION = "could not read it from the server"
UNREADABLE = {f"/v1/sessions/{SESSION}": 503}


@pytest.fixture(autouse=True)
def _runner(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    monkeypatch.setenv("OMNIGENT_RUNNER_WORKSPACE", str(tmp_path))
    monkeypatch.setenv("RUNNER_SERVER_URL", "http://server.example.com")
    monkeypatch.setattr(orchestration, "_LAUNCH_CONFIG_FETCH_ATTEMPTS", 1)
    monkeypatch.setattr(project_connection_runner, "_READ_AGAIN_AFTER_S", 0)
    yield
    project_connection_enforce._last_known.clear()


def _project(family: str, *, enforce: bool = True) -> dict[str, Any]:
    binding = {"source": "managed", "connection_id": "0" * 32, "enforce": enforce}
    return {PROJECT: {"config": {"connections": {family: binding}}}}


def _routed(family: str) -> dict[str, str]:
    return routed_labels(f"{family}+isolated", "conn-1")


async def _start(
    family: str,
    monkeypatch: pytest.MonkeyPatch,
    session: dict[str, Any],
    *,
    answers: dict[str, Any] | None = None,
    envelope: bool = False,
    auth: ApiKeyAuth | None = None,
    upstream: bool = False,
    asked: list[str] | None = None,
) -> list[str]:
    """Start *session* as far as its terminal; returns the server paths the runner read.

    :param answers: What the server answers by path: a body, a status or an error, or a list
        with one of them for each request.
    :param envelope: Hand the session over with the start instead of letting the runner read it.
    :param asked: Receives the paths too, for a start that is refused.
    :param upstream: Run upstream's own launch, not a stand-in for it.
    """
    read: list[str] = [] if asked is None else asked
    bodies = {f"/v1/sessions/{SESSION}": session, **ON, **(answers or {})}

    def answer(request: httpx.Request) -> httpx.Response:
        read.append(request.url.path)
        body = bodies[request.url.path]
        if isinstance(body, list):
            body = body.pop(0)
        if isinstance(body, Exception):
            raise body
        return httpx.Response(body) if isinstance(body, int) else httpx.Response(200, json=body)

    async def terminal(session_id: str, *_args: Any, **launch: Any) -> Any:
        # Upstream's launch starts with this read.
        load = {name: launch[name] for name in ("server_client", "session_init")}
        if family == "claude":
            await orchestration._load_claude_launch_metadata(session_id=session_id, **load)
        else:
            await orchestration._codex_native_launch_config(session_id=session_id, **load)
        return "started"

    if not upstream:
        monkeypatch.setattr(orchestration, f"_auto_create_{family}_terminal", terminal)
    init = None
    if envelope:
        fields: dict[str, Any] = {
            "workspace": None,
            "model_override": None,
            "external_session_id": None,
        }
        fields |= {"reasoning_effort": None, "terminal_launch_args": None, "labels": {}}
        fields |= {"harness_override": None, "cost_control_mode_override": None}
        init = RunnerSessionInitEnvelope(
            protocol_version=SESSION_INIT_PROTOCOL_VERSION,
            server_version="test",
            session_id=SESSION,
            agent_id="agent",
            snapshot=RunnerSessionInitSnapshot(
                created_at=0, updated_at=0, **{**fields, **session}
            ),
        )
    spec = AgentSpec(
        spec_version=1,
        name="agent",
        executor=ExecutorSpec(type="omnigent", config={"harness": f"{family}-native"}, auth=auth),
    )
    async with httpx.AsyncClient(
        base_url="http://server.example.com", transport=httpx.MockTransport(answer)
    ) as client:
        ctx = orchestration.NativeLaunchContext(
            SESSION, Mock(), Mock(), server_client=client, agent_spec=spec, session_init=init
        )
        assert await getattr(orchestration, f"_launch_{family}")(ctx) == "started"
    return read


STARTS: dict[str, dict[str, Any]] = {
    "first": {},
    "resume": {"external_session_id": "0b7c1f0e-0000-4000-8000-000000000001"},
    "fork": {"labels": {FORK_SOURCE_LABEL_KEY: "source", FORK_CARRY_HISTORY_LABEL_KEY: "1"}},
    "by-another-agent": CHILD,
}


@pytest.mark.parametrize("family", FAMILIES)
@pytest.mark.parametrize("name", STARTS)
@pytest.mark.parametrize("envelope", [True, False], ids=["envelope", "read"])
async def test_every_start_without_the_connection_is_refused_where_the_project_enforces_it(
    envelope: bool, name: str, family: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    start = STARTS[name]
    filed: dict[str, Any] = start if name == "by-another-agent" else {**FILED, **start}
    enforced = f"copilot,{family}"
    labels = start.get("labels") or {}
    if envelope:
        filed = {**filed, "labels": {**labels, ENFORCED_FAMILIES_LABEL_KEY: enforced}}
        filed.pop("project_id", None)
    server = {**_project(family), PARENT: FILED}
    with pytest.raises(ProjectConnectionError, match=WITHOUT.format(family=family.title())):
        await _start(family, monkeypatch, filed, answers=server, envelope=envelope)

    # The same start with the connection does not read the project.
    routed = {**filed, "labels": {**(filed.get("labels") or {}), **_routed(family)}}
    read = await _start(family, monkeypatch, routed, answers=server, envelope=envelope)
    assert read == ([] if envelope else [f"/v1/sessions/{SESSION}", "/v1/info"])


@pytest.mark.parametrize("family", FAMILIES)
async def test_a_refused_start_keeps_the_state_of_the_session_before_it(
    family: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    package = {"claude": claude_bridge, "codex": codex_bridge}[family]
    monkeypatch.setattr(package, "_BRIDGE_ROOT", tmp_path / "bridges")
    if family == "claude":
        monkeypatch.setattr(claude_bridge, "_TRUSTED_PARENT", tmp_path)
        folder = claude_bridge.prepare_bridge_dir(SESSION, bridge_id=SESSION, workspace=tmp_path)
    else:
        folder = codex_bridge.prepare_bridge_dir(SESSION)
    (folder / package._STATE_FILE).write_text("before", encoding="utf-8")
    asked: list[str] = []
    server = {**_project(family), f"/v1/sessions/{SESSION}/labels": {"labels": {}}}

    with pytest.raises(ProjectConnectionError, match=WITHOUT.format(family=family.title())):
        await _start(family, monkeypatch, FILED, answers=server, upstream=True, asked=asked)

    assert (folder / package._STATE_FILE).read_text(encoding="utf-8") == "before"
    assert asked == [f"/v1/sessions/{SESSION}", "/v1/info", PROJECT]


@pytest.mark.parametrize("envelope", [True, False], ids=["envelope", "read"])
async def test_a_refused_codex_start_leaves_out_no_server_and_tells_nobody(
    envelope: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    done: list[str] = []
    read_session = orchestration._codex_native_launch_config

    async def read_then_leave_out(**session: Any) -> Any:
        found = await read_session(**session)
        done.append("left out")
        omnigent_server_names._leave_out(["omnigent_"])
        return found

    def notice(_session_id: str, key: str, _post: object) -> None:
        done.append(key)

    monkeypatch.setattr(orchestration, "_codex_native_launch_config", read_then_leave_out)
    monkeypatch.setattr(launch_notes, "hold", notice)
    stamp = {ENFORCED_FAMILIES_LABEL_KEY: "codex"} if envelope else {}
    server = _project("codex")
    with pytest.raises(ProjectConnectionError, match=WITHOUT.format(family="Codex")):
        filed = {**FILED, "labels": stamp}
        await _start("codex", monkeypatch, filed, answers=server, envelope=envelope)
    assert done == []

    routed = {**FILED, "labels": {**stamp, **_routed("codex")}}
    await _start("codex", monkeypatch, routed, answers=server, envelope=envelope)
    assert done == ["left out", "mcp_server_name_reserved"]


LEAVING = {
    "claude": [
        (["--settings", "team.json"], "--settings"),
        (["--settings=team.json"], "--settings"),
        (["--model", "opus", "--cloud"], "--cloud"),
        (["--remote=task"], "--remote"),
        (["--teleport"], "--teleport"),
        (["--environment", "team"], "--environment"),
        (["--desktop"], "--desktop"),
        # Claude Code takes this ``--`` as the prompt text and goes on reading options.
        (["--append-system-prompt", "--", "--settings", "team.json"], "--settings"),
    ],
    "codex": [
        (["--profile", "team"], "--profile"),
        (["-pteam"], "-p"),
        (["--oss", "--local-provider", "ollama"], "--oss"),
        (["--cloud"], "--cloud"),
        (["-c", "model_provider=team"], "-c model_provider"),
        (["-cmodel_provider=team"], "-c model_provider"),
        (["-c=model_provider=team"], "-c model_provider"),
        (["--search", '--config=model_provider = "team"'], "-c model_provider"),
        (["-c", "profile=team"], "-c profile"),
    ],
}


@pytest.mark.parametrize(
    ("family", "args", "named"),
    [
        pytest.param(family, args, named, id=" ".join(args))
        for family, cases in LEAVING.items()
        for args, named in cases
    ],
)
async def test_arguments_replaced_after_creation_cannot_leave_an_enforced_connection(
    family: str, args: list[str], named: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = {"labels": _routed(family), "terminal_launch_args": args}
    stamped = {**session, "labels": {**_routed(family), ENFORCED_FAMILIES_LABEL_KEY: family}}
    refusal = f"requires its {family.title()} connection, and the launch argument {named} could"
    with pytest.raises(ProjectConnectionError, match=refusal):
        await _start(family, monkeypatch, stamped, envelope=True)
    filed = {**FILED, **session}
    with pytest.raises(ProjectConnectionError, match=refusal):
        await _start(family, monkeypatch, filed, answers=_project(family))

    not_enforced = _project(family, enforce=False)
    await _start(family, monkeypatch, filed, answers=not_enforced)
    await _start(family, monkeypatch, session, answers={})


@pytest.mark.parametrize(
    ("family", "args"),
    [
        ("claude", ["--bg", "--remote-control", "team", "--", "--settings", "text"]),
        ("codex", ["-c", "model=team", "--local-provider", "ollama", "--", "--oss"]),
        ("codex", ["--model", "team", "-c", 'model_providers.team.name="model_provider"']),
        ("codex", ["-c", 'profiles.team.model="profile"']),
    ],
)
async def test_arguments_that_stay_on_the_connection_start(
    family: str, args: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    labels = {**_routed(family), ENFORCED_FAMILIES_LABEL_KEY: family}
    session = {"labels": labels, "terminal_launch_args": args}
    assert await _start(family, monkeypatch, session, envelope=True) == []


@pytest.mark.parametrize("family", FAMILIES)
@pytest.mark.parametrize(
    ("session", "answers"),
    [
        pytest.param({}, {}, id="in-no-project"),
        pytest.param(CHILD, {PARENT: {}}, id="sub-agent-in-no-project"),
        pytest.param(FILED, _project("copilot"), id="another-family-is-enforced"),
        pytest.param(FILED, {PROJECT: {"config": {}}}, id="none-bound"),
        pytest.param(FILED, {**OFF, PROJECT: 404}, id="feature-off"),
        pytest.param(FILED, {PROJECT: 404}, id="project-not-found"),
        pytest.param(CHILD, {PARENT: 404}, id="parent-not-found"),
        pytest.param(
            FILED, {PROJECT: {"config": {}, "shared": True}}, id="shared-with-the-caller"
        ),
    ],
)
async def test_a_session_is_left_alone_where_nothing_is_known_to_be_enforced(
    session: dict[str, Any],
    answers: dict[str, Any],
    family: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _start(family, monkeypatch, session, answers=answers)
    if not session:
        await _start(family, monkeypatch, session, envelope=True)


@pytest.mark.parametrize("family", FAMILIES)
@pytest.mark.parametrize("lost", [404, 503, httpx.ConnectError("refused"), "envelope"], ids=str)
@pytest.mark.parametrize("enforced", [True, False, None])
async def test_a_start_that_cannot_read_the_project_follows_what_was_last_known(
    enforced: bool | None, lost: Any, family: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    if enforced is not None:
        known = {**_routed(family), ENFORCED_FAMILIES_LABEL_KEY: family if enforced else ""}
        await _start(family, monkeypatch, {"labels": known}, envelope=True)

    async def start(labels: dict[str, str]) -> None:
        if lost == "envelope":
            unknown = {**labels, ENFORCED_FAMILIES_LABEL_KEY: "unknown"}
            await _start(family, monkeypatch, {"labels": unknown}, envelope=True)
        else:
            session = {**FILED, "labels": labels}
            await _start(family, monkeypatch, session, answers={PROJECT: lost})

    refusal = {True: WITHOUT, None: None if lost == 404 else UNREAD}.get(enforced)
    if refusal is None:
        await start({})
    else:
        with pytest.raises(ProjectConnectionError, match=refusal.format(family=family.title())):
            await start({})
    await start(_routed(family))  # on its connection nothing needs to be known
    # Moved out of the project, or the project was deleted: nothing holds it up any more.
    await _start(family, monkeypatch, {}, envelope=True)
    await _start(family, monkeypatch, {})


async def test_a_claude_session_that_cannot_be_read_does_not_fall_back_to_the_host_login(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Upstream starts Claude with defaults then, which drops the session's connection too."""
    for known in (None, "claude", ""):
        if known is not None:
            labels = {**_routed("claude"), ENFORCED_FAMILIES_LABEL_KEY: known}
            await _start("claude", monkeypatch, {"labels": labels}, envelope=True)
        if known == "":
            await _start("claude", monkeypatch, {}, answers=UNREADABLE)
        else:
            with pytest.raises(ProjectConnectionError, match=UNREAD_SESSION):
                await _start("claude", monkeypatch, {}, answers=UNREADABLE)
        await _start("claude", monkeypatch, {}, answers={**UNREADABLE, **OFF})


@pytest.mark.parametrize("envelope", [True, False], ids=["envelope", "read"])
@pytest.mark.parametrize("connected", [True, False])
async def test_a_claude_session_in_no_project_starts_again_when_it_cannot_be_read(
    connected: bool, envelope: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One that kept its connection, as after its project was deleted, would start without it."""
    session = {"labels": _routed("claude") if connected else {}}
    await _start("claude", monkeypatch, session, envelope=envelope)
    if connected:
        with pytest.raises(ProjectConnectionError, match=UNREAD_SESSION):
            await _start("claude", monkeypatch, session, answers=UNREADABLE)
    else:
        await _start("claude", monkeypatch, session, answers=UNREADABLE)


@pytest.mark.parametrize("failure", [503, httpx.ReadTimeout("slow")], ids=str)
async def test_one_failed_read_of_the_project_does_not_refuse_the_start(
    failure: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project("claude", enforce=False)[PROJECT]
    read = await _start("claude", monkeypatch, FILED, answers={PROJECT: [failure, project]})
    assert read.count(PROJECT) == 2


@pytest.mark.parametrize("failure", [404, 503, httpx.ReadTimeout("slow")], ids=str)
async def test_a_claude_start_reads_its_session_a_second_time(
    failure: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = f"/v1/sessions/{SESSION}"
    read = await _start("claude", monkeypatch, {}, answers={path: [failure, {}]})
    assert read == [path, path]
    # What the second read finds counts.
    enforcing = {path: [failure, FILED], **_project("claude")}
    with pytest.raises(ProjectConnectionError, match=WITHOUT.format(family="Claude")):
        await _start("claude", monkeypatch, {}, answers=enforcing)


@pytest.mark.parametrize("family", FAMILIES)
@pytest.mark.parametrize("envelope", [True, False], ids=["envelope", "read"])
async def test_an_agents_own_credential_starts_only_where_nothing_is_enforced(
    envelope: bool, family: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    options: dict[str, Any] = {"auth": ApiKeyAuth(api_key="sk-agent"), "envelope": envelope}
    for enforce in (False, True):
        labels = {ENFORCED_FAMILIES_LABEL_KEY: family if enforce else ""} if envelope else {}
        server = _project(family, enforce=enforce)
        # The agent of a session with the connection can get a credential later.
        for route in ({}, _routed(family)):
            session = {**({} if envelope else FILED), "labels": {**labels, **route}}
            if not enforce:
                await _start(family, monkeypatch, session, answers=server, **options)
                continue
            with pytest.raises(ProjectConnectionError, match="has its own sign-in"):
                await _start(family, monkeypatch, session, answers=server, **options)


async def test_another_harness_reading_its_session_is_not_checked() -> None:
    async def snapshot(**_: Any) -> SimpleNamespace:
        raise AssertionError("no request")

    await project_connection_enforce.check_read_session(SESSION, FILED, snapshot)
