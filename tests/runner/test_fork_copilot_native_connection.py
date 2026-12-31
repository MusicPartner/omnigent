"""What the runner starts a native Copilot session with, per kind of connection.

Every launch runs upstream's own ``_auto_create_copilot_terminal``; only the server's HTTP
answers and the terminal behind the registry are fake. What Copilot sees is read from the
pane's real environment builder, over a host that has a GitHub login of its own.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from itertools import pairwise
from pathlib import Path
from typing import Any

import httpx
import pytest

from omnigent._fork import project_connection_copilot
from omnigent._fork.copilot_routes import native_launch_contribution
from omnigent.errors import OmnigentError
from omnigent.harnesses.copilot_native.bridge import (
    copilot_session_id_for_conversation,
    copilot_session_state_dir,
)
from omnigent.inner.copilot_provider import copilot_route, provider_handoff_env
from omnigent.inner.datamodel import TerminalEnvSpec
from omnigent.inner.terminal import terminal_pane_environment
from omnigent.project_connections import ProjectConnectionError
from omnigent.runner import harness_connection
from omnigent.runtime import launch_contributions
from omnigent.runtime.launch_contributions import LaunchRequest, LaunchStage
from omnigent.stores.conversation_store import (
    FORK_CARRY_HISTORY_LABEL_KEY,
    FORK_SOURCE_LABEL_KEY,
)
from tests._helpers.managed_route import routed_labels
from tests.runner.test_fork_copilot_native_launch import SESSION, start  # noqa: F401
from tests.runner.test_fork_native_connection_launch import (
    CASES,
    DELIVERED,
    GATEWAY,
    GATEWAY_REFUSED,
    HOST_KEY,
    KEY,
    NO_SERVER,
    NOT_FETCHED,
    SERVER_URL,
    UNREACHABLE,
    Case,
    _key_missing,
    _serve,
)
from tests.runner.test_fork_passthrough_delivery import _SignIn

COPILOT_PROXY = "https://gateway.example.com/copilot"
GITHUB_TOKEN = "gho-fixture-token"
CONN = routed_labels("copilot+isolated", "conn-1")
# What a host can have set for the Copilot CLI: its login, and a provider of the person's own.
HOST = {
    "COPILOT_GITHUB_TOKEN": HOST_KEY,
    "GH_TOKEN": HOST_KEY,
    "GITHUB_TOKEN": HOST_KEY,
    "GITHUB_COPILOT_GITHUB_TOKEN": HOST_KEY,
    "GITHUB_COPILOT_AGENT_GITHUB_TOKEN": HOST_KEY,
    "COPILOT_MODEL": "host-model",
    "COPILOT_PROVIDERS_CONFIG": "providers.json",
    "COPILOT_PROVIDER_BASE_URL": "https://host.example.com",
    "COPILOT_PROVIDER_BEARER_TOKEN": HOST_KEY,
}
ON_THE_KEY = {
    "COPILOT_PROVIDER_TYPE": "openai",
    "COPILOT_PROVIDER_BASE_URL": GATEWAY,
    "COPILOT_PROVIDER_API_KEY": KEY,
    "COPILOT_PROVIDER_WIRE_API": "completions",
    "COPILOT_MODEL": "team-sonnet",
}


@pytest.fixture(autouse=True)
def _host_login(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in HOST.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(harness_connection, "sign_in_adapter", lambda _: _SignIn(GITHUB_TOKEN))


def _seen_by_copilot(spec: TerminalEnvSpec) -> dict[str, str]:
    """The login, provider and model variables of the pane *spec* starts."""
    pane = terminal_pane_environment(inherit_env=True, env=spec.env, env_unset=spec.env_unset)
    assert not [name for name in pane if name.startswith("OMNIGENT_COPILOT_PROVIDER")]
    assert "OMNIGENT_MANAGED_CONNECTION_KEY" not in pane
    return {
        name: value
        for name, value in pane.items()
        if name in HOST or name.startswith("COPILOT_PROVIDER")
    }


# expected refusal, or what Copilot sees
LAUNCHES: dict[str, str | dict[str, str]] = {
    "no-connection": HOST,
    "optional": ON_THE_KEY,
    "enforced": ON_THE_KEY,
    "own-login": {
        **ON_THE_KEY,
        "COPILOT_PROVIDER_BASE_URL": COPILOT_PROXY,
        "COPILOT_PROVIDER_API_KEY": GITHUB_TOKEN,
        "COPILOT_PROVIDER_HEADERS": f"X-Archestra-Agent-Id: github_copilot_cli\n"
        f"X-Archestra-Virtual-Key: {KEY}",
    },
    "key-missing": _key_missing("Copilot"),
    "gateway-not-allowed": GATEWAY_REFUSED,
    "server-unreachable": UNREACHABLE,
    "fetch-fails": NOT_FETCHED,
    "no-server-address": NO_SERVER,
}


@pytest.mark.parametrize("name", CASES)
async def test_a_native_copilot_launch_per_kind_of_connection(
    name: str,
    start: Callable[..., Any],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    tmp_path: Path,
) -> None:
    caplog.set_level(logging.DEBUG)
    expected, case, asked = LAUNCHES[name], CASES[name], []
    if name == "own-login":
        case = Case({**(case.answer or {}), "copilot_base_url": COPILOT_PROXY})
    monkeypatch.setattr(
        project_connection_copilot, "fetch_managed_connection", _serve(case, monkeypatch, asked)
    )
    labels = CONN if case.routed else {}
    if isinstance(expected, str):
        with pytest.raises(ProjectConnectionError) as refused:
            await start(labels=labels)
        assert refused.value.message == expected
    else:
        spec = await start(labels=labels)
        assert _seen_by_copilot(spec) == expected
        assert not [arg for arg in spec.args if KEY in arg or GITHUB_TOKEN in arg]
        # A settings file in the repository would replace a model that only the variable names.
        named = [value for arg, value in pairwise(spec.args) if arg == "--model"]
        assert named == ([expected["COPILOT_MODEL"]] if case.routed else [])
        pane = spec.env or {}
        assert ("COPILOT_TELEMETRY_DISABLED" in pane) == case.routed
    assert asked == ([SERVER_URL] if case.routed and case.server_url else [])
    # The bridge folder and the Copilot home are both under this folder.
    files = [path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()]
    assert files or isinstance(expected, str)
    for secret in (KEY, GITHUB_TOKEN):
        assert secret not in caplog.text
        assert not [content for content in files if secret.encode() in content]


@pytest.mark.parametrize(
    ("picked", "launch_args", "model"),
    [
        # The connection's own name for an alias; the CLI runs the last ``--model``.
        ("team-gpt", None, "openai:team-gpt"),
        (None, ["--model=team-gpt"], "openai:team-gpt"),
        # GitHub's account would choose the model for ``auto``: the connection's default runs.
        ("auto", None, "team-sonnet"),
        (None, ["--model=auto"], "team-sonnet"),
        (None, ["--model=Auto"], "team-sonnet"),
        (None, ["--model", "auto"], "team-sonnet"),
        # There is no allowlist: an id the connection does not list goes to its gateway.
        ("openai:other", None, "openai:other"),
    ],
)
async def test_a_chosen_model_gets_the_connections_name(
    picked: str | None,
    launch_args: list[str] | None,
    model: str,
    start: Callable[..., Any],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fetch = _serve(CASES["enforced"], monkeypatch, [])
    monkeypatch.setattr(project_connection_copilot, "fetch_managed_connection", fetch)
    spec = await start(labels=CONN, model_override=picked, launch_args=launch_args)
    assert spec.env["COPILOT_MODEL"] == model
    last = max(index for index, arg in enumerate(spec.args) if arg.startswith("--model"))
    assert spec.args[last + 1] == model


@pytest.mark.parametrize("launch_args", [None, ["--model=auto"]], ids=["picked", "argument"])
async def test_auto_is_refused_when_the_connection_offers_no_models(
    launch_args: list[str] | None,
    start: Callable[..., Any],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fetch = _serve(Case({**DELIVERED, "models": []}), monkeypatch, [])
    monkeypatch.setattr(project_connection_copilot, "fetch_managed_connection", fetch)
    picked = None if launch_args else "auto"
    with pytest.raises(OmnigentError, match="offers no models"):
        await start(labels=CONN, model_override=picked, launch_args=launch_args)


def test_a_provider_setting_of_the_terminal_itself_is_cleared() -> None:
    handoff = provider_handoff_env(copilot_route(GATEWAY, KEY, ({"id": "large"},), ()))
    env = {**handoff, "COPILOT_PROVIDER_API_KEY_COMMAND": "print-another-key"}
    contribution = native_launch_contribution(
        LaunchRequest(LaunchStage.NATIVE_SESSION, "copilot-native", "copilot-native", SESSION, env)
    )
    assert contribution is not None
    assert "COPILOT_PROVIDER_API_KEY_COMMAND" in contribution.env_unset


async def test_a_relaunch_uses_the_connection_the_session_has_now(
    start: Callable[..., Any],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    launch_contributions.note_session_labels(SESSION, CONN)
    keys = {"conn-1": "sk-fixture-first", "conn-2": "sk-fixture-second"}

    async def fetch(connection_id: str, **kwargs: Any) -> Any:
        answer = Case({**DELIVERED, "api_key": keys[connection_id]})
        return await _serve(answer, monkeypatch, [])(connection_id, **kwargs)

    monkeypatch.setattr(project_connection_copilot, "fetch_managed_connection", fetch)
    for connection_id, key in keys.items():
        spec = await start(labels=routed_labels("copilot+isolated", connection_id))
        assert _seen_by_copilot(spec)["COPILOT_PROVIDER_API_KEY"] == key
    assert _seen_by_copilot(await start()) == HOST


def _project(family: str = "copilot", *, enforce: bool = True) -> dict[str, Any]:
    binding = {"source": "managed", "connection_id": "0" * 32, "enforce": enforce}
    return {"/v1/projects/p1": {"config": {"connections": {family: binding}}}}


ON = {"/v1/info": {"features": {"project_connections": True}}}
OFF = {"/v1/info": {"features": {"project_connections": False}}}
FILED = {"project_id": "p1"}
CHILD = {"parent_session_id": "conv_parent"}
PARENT = "/v1/sessions/conv_parent"
ENFORCED = "requires its Copilot connection"
UNKNOWN = "could not check the project's Copilot connection"


@pytest.mark.parametrize(
    ("session", "answers", "refusal"),
    [
        pytest.param(FILED, {**ON, **_project()}, ENFORCED, id="enforcing-switched-on-later"),
        pytest.param(
            {**FILED, "labels": routed_labels("claude+isolated", "conn-1")},
            {**ON, **_project()},
            ENFORCED,
            id="agent-changed-from-claude-to-native-copilot",
        ),
        pytest.param(
            {**FILED, "labels": {"omnigent.ui": "chat"}},
            {**ON, **_project()},
            ENFORCED,
            id="native-terminal-in-a-session-of-another-harness",
        ),
        pytest.param(
            CHILD,
            {**ON, **_project(), PARENT: FILED},
            ENFORCED,
            id="sub-agent-moved-in-with-its-parent",
        ),
        pytest.param(FILED, {**ON, "/v1/projects/p1": 404}, None, id="project-not-found"),
        pytest.param(FILED, {**ON, "/v1/projects/p1": {}}, UNKNOWN, id="project-without-config"),
        pytest.param(
            FILED,
            {**ON, "/v1/projects/p1": {"config": {}, "shared": True}},
            None,
            id="project-only-shared-with-the-caller",
        ),
        pytest.param(
            FILED,
            {**ON, "/v1/projects/p1": httpx.ConnectError("refused")},
            UNKNOWN,
            id="server-unreachable",
        ),
        pytest.param(CHILD, {**ON, PARENT: 404}, None, id="parent-not-found"),
        pytest.param(CHILD, {**ON, PARENT: 503}, UNKNOWN, id="parent-not-readable"),
        pytest.param(FILED, {"/v1/info": 503, **_project()}, ENFORCED, id="features-unknown"),
        pytest.param(FILED, {**ON, **_project(enforce=False)}, None, id="optional"),
        pytest.param(FILED, {**ON, **_project("claude")}, None, id="only-claude-is-enforced"),
        pytest.param(FILED, {**ON, "/v1/projects/p1": {"config": {}}}, None, id="none-bound"),
        pytest.param(FILED, {**OFF, "/v1/projects/p1": 404}, None, id="feature-off"),
        pytest.param({}, {"/v1/info": 503}, None, id="in-no-project"),
        pytest.param(CHILD, {**ON, PARENT: {}}, None, id="sub-agent-in-no-project"),
    ],
)
async def test_a_session_without_a_connection_starts_only_where_none_is_enforced(
    session: dict[str, Any],
    answers: dict[str, Any],
    refusal: str | None,
    start: Callable[..., Any],  # noqa: F811
) -> None:
    if refusal is None:
        assert _seen_by_copilot(await start(answers=answers, **session)) == HOST
        return
    with pytest.raises(ProjectConnectionError, match=refusal):
        await start(answers=answers, **session)


@pytest.mark.parametrize("answer", [404, 503])
@pytest.mark.parametrize("enforced", [True, False])
async def test_a_project_without_an_answer_keeps_what_the_last_start_found(
    enforced: bool,
    answer: int,
    start: Callable[..., Any],  # noqa: F811
) -> None:
    for answers in (_project(enforce=enforced), {"/v1/projects/p1": answer}):
        if enforced:
            with pytest.raises(ProjectConnectionError, match=ENFORCED):
                await start(answers={**ON, **answers}, **FILED)
        else:
            assert _seen_by_copilot(await start(answers={**ON, **answers}, **FILED)) == HOST
    # A deleted project has no sessions any more.
    assert _seen_by_copilot(await start(answers=ON)) == HOST


LONG_FLAGS = (
    "--connect",
    "--cloud",
    "--environment",
    "--ahp",
    "--host-environment",
    "--resume",
    "--session-id",
    "--auth-token-env",
    "--config-dir",
)
LEAVING = [
    *([flag, "other"] for flag in (*LONG_FLAGS, "-r", "-sr")),
    *([f"{flag}=other"] for flag in LONG_FLAGS),
    *(
        [flag]
        for flag in (
            "-rother",
            "-srother",
            "-ssrother",
            "--connect",
            "--cloud",
            "--continue",
            "--remote",
            "--host-ahp",
            "--server",
            "--headless",
            "--ui-server",
            "-r",
        )
    ),
    ["--model", "team-gpt", "--connect"],
]


@pytest.fixture
def connected(monkeypatch: pytest.MonkeyPatch) -> None:
    fetch = _serve(CASES["enforced"], monkeypatch, [])
    monkeypatch.setattr(project_connection_copilot, "fetch_managed_connection", fetch)


@pytest.mark.usefixtures("connected")
@pytest.mark.parametrize("launch_args", LEAVING, ids=" ".join)
async def test_stored_arguments_cannot_take_a_session_off_an_enforced_connection(
    launch_args: list[str],
    start: Callable[..., Any],  # noqa: F811
) -> None:
    routed = {"labels": CONN, "launch_args": launch_args, **FILED}
    with pytest.raises(ProjectConnectionError, match="the launch argument -"):
        await start(answers={**ON, **_project()}, **routed)
    spec = await start(answers={**ON, **_project(enforce=False)}, **routed)
    assert spec.args[: len(launch_args)] == launch_args


@pytest.mark.usefixtures("connected")
@pytest.mark.parametrize(
    ("session", "answers", "refusal"),
    [
        pytest.param(CHILD, {**_project(), PARENT: FILED}, "argument --connect", id="sub-agent"),
        pytest.param(FILED, {"/v1/projects/p1": 503}, UNKNOWN, id="project-not-readable"),
        pytest.param(FILED, {"/v1/projects/p1": 404}, None, id="project-not-found"),
        pytest.param({}, {}, None, id="in-no-project"),
    ],
)
async def test_the_project_decides_about_arguments_that_leave_the_connection(
    session: dict[str, Any],
    answers: dict[str, Any],
    refusal: str | None,
    start: Callable[..., Any],  # noqa: F811
) -> None:
    launch = {"labels": CONN, "answers": {**ON, **answers}, **session}
    if refusal is None:
        assert "--connect" in (await start(launch_args=["--connect"], **launch)).args
    else:
        with pytest.raises(ProjectConnectionError, match=refusal):
            await start(launch_args=["--connect"], **launch)
    # Without such an argument the project is not read.
    await start(launch_args=["--model", "team-gpt"], **launch)


@pytest.mark.usefixtures("connected")
@pytest.mark.parametrize(
    ("recorded", "labels", "added"),
    [
        pytest.param(True, {}, "--resume", id="resume"),
        pytest.param(
            False,
            {FORK_SOURCE_LABEL_KEY: "conv_source", FORK_CARRY_HISTORY_LABEL_KEY: "1"},
            "--session-id",
            id="fork",
        ),
    ],
)
async def test_the_session_id_that_omnigent_adds_is_not_refused(
    recorded: bool,
    labels: dict[str, str],
    added: str,
    start: Callable[..., Any],  # noqa: F811
) -> None:
    own_id = copilot_session_id_for_conversation(SESSION)
    if recorded:
        copilot_session_state_dir(own_id).mkdir(parents=True)
    spec = await start(
        labels={**CONN, **labels},
        launch_args=["--model", "team-gpt"],
        external_session_id=own_id if recorded else None,
        answers={**ON, **_project()},
        **FILED,
    )
    assert (added, own_id) in pairwise(spec.args)
