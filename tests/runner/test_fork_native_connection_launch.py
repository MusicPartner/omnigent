"""What the runner starts a native Claude or Codex session with, per kind of connection.

Both tables drive the runner's own launch function; only the HTTP answer of the server,
the terminal registry and the app-server builder are fake.
"""

from __future__ import annotations

import asyncio
import functools
import json
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from omnigent._fork import project_connection_native
from omnigent._fork.project_connection_native import ClaudeLaunchPlan, CodexLaunchPlan
from omnigent._platform import IS_WINDOWS
from omnigent.harnesses.claude_native import bridge as claude_bridge
from omnigent.harnesses.claude_native import diagnostics
from omnigent.harnesses.claude_native import main as claude_main
from omnigent.harnesses.codex_native import app_server as codex_app_server
from omnigent.harnesses.codex_native import bridge as codex_bridge
from omnigent.harnesses.codex_native import forwarder as codex_forwarder
from omnigent.inner.datamodel import OSEnvSandboxSpec, OSEnvSpec
from omnigent.project_connections import (
    MANAGED_CONNECTION_LABEL_KEY,
    PROJECT_CONNECTION_LABEL_KEY,
    ProjectConnectionError,
    ambient_credentials_to_strip,
)
from omnigent.runner.harness_connection import prepare_route, spawn_contribution
from omnigent.runner.identity import RUNNER_TUNNEL_BINDING_TOKEN_ENV_VAR
from omnigent.runner.managed_connection_delivery import (
    CODEX_KEY_ENV,
    CODEX_PROVIDER_ID,
    fetch_managed_connection,
)
from omnigent.runner.native import orchestration
from omnigent.runner.resource_registry import SessionResourceRegistry
from omnigent.runner.session_init_protocol import (
    SESSION_INIT_PROTOCOL_VERSION,
    RunnerSessionInitEnvelope,
    RunnerSessionInitSnapshot,
)
from omnigent.runtime.launch_contributions import LaunchRequest, LaunchStage, route_request
from omnigent.spec.types import AgentSpec
from tests._helpers.managed_route import routed_labels
from tests.runner.test_fork_codex_managed_resume import _launch as launch_codex

SERVER_URL = "http://server.example.com"
GATEWAY = "https://gateway.example.com/v1"
CLAUDE_GATEWAY = "https://gateway.example.com/anthropic"
CODEX_GATEWAY = "https://gateway.example.com/openai"
KEY = "sk-fixture-1234567890"
HOST_KEY = "host-login"
_CLAUDE_CREDENTIALS = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN")
_CLAUDE_NAMES = (
    *_CLAUDE_CREDENTIALS,
    "OMNIGENT_CLAUDE_KEY_CLAUDE",
    "ANTHROPIC_BASE_URL",
    "ANTHROPIC_MODEL",
)

DELIVERED = {
    "connected": True,
    "api_key": KEY,
    "base_url": GATEWAY,
    "anthropic_base_url": CLAUDE_GATEWAY,
    "openai_base_url": CODEX_GATEWAY,
    "models": [
        {"id": "team-sonnet", "families": ["claude"], "default": True},
        {"id": "openai:team-gpt", "families": ["codex"], "default": True},
    ],
}
KEY_MISSING = {"problem": "connection_key_missing", "enforced": True}

UNREACHABLE = (
    "The project's connection can't be used: the host can't reach the server (ConnectError). "
    "Check the host's network connection, then start the session again."
)
NOT_FETCHED = "The project's connection could not be read for this session. Start it again."
NO_SERVER = (
    "The project's connection can't be used: Omnigent on the host is not connected to a server. "
    "Restart Omnigent there, then start the session again."
)


def _key_missing(harness: str) -> str:
    return (
        f"This project's connection has no inference API key, which {harness} needs. Add it "
        "under Settings > Model connections, then start the session again."
    )


@dataclass(frozen=True)
class Case:
    """One kind of connection: what the server answers when the runner asks for the key."""

    answer: dict[str, Any] | Exception | None
    server_url: str | None = SERVER_URL

    @property
    def routed(self) -> bool:
        return self.answer is not None


CASES = {
    "no-connection": Case(None),
    "optional": Case({**DELIVERED, "enforced": False}),
    "enforced": Case({**DELIVERED, "enforced": True}),
    "own-login": Case({**DELIVERED, "auth_mode": "subscription_passthrough"}),
    "key-missing": Case(KEY_MISSING),
    "server-unreachable": Case(httpx.ConnectError(f"refused {KEY}")),
    "fetch-fails": Case(RuntimeError(f"sign-in answered {KEY}")),
    "no-server-address": Case(DELIVERED, server_url=None),
}


@dataclass
class Launched:
    """What one launch handed to the harness process, or why it refused."""

    refusal: str | None = None
    asked: list[str] = field(default_factory=list)
    """The server addresses the key was asked from."""
    env: dict[str, str | None] = field(default_factory=dict)
    """What the process sees of the family's credentials and endpoint."""
    isolated: bool = False
    """The process does not see the person's own login files."""
    argv: tuple[str, ...] = ()
    settings: dict[str, Any] = field(default_factory=dict)
    """The ``env`` of the session's own settings file."""
    process: dict[str, str | None] = field(default_factory=dict)
    """Everything the launch sets for the process, over the host's own login."""
    file: dict[str, Any] = field(default_factory=dict)
    """The session's own settings file."""


@pytest.fixture
def runner_host(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """A host with its own login and isolated bridge state; returns the workspace."""
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    monkeypatch.setattr(claude_bridge, "_TRUSTED_PARENT", tmp_path)
    monkeypatch.setattr(claude_bridge, "_BRIDGE_ROOT", tmp_path / "claude-bridge")
    monkeypatch.setattr(codex_bridge, "_BRIDGE_ROOT", tmp_path / "codex-bridge")
    monkeypatch.setattr("omnigent.runner._entry._make_auth_token_factory", lambda: None)
    monkeypatch.setattr("omnigent.inference_config.load_runtime_inference_config", dict)
    monkeypatch.setattr("omnigent.config.load_effective_config", dict)
    monkeypatch.setenv("OMNIGENT_RUNNER_WORKSPACE", str(workspace))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "person"))
    monkeypatch.delenv("DATABRICKS_CONFIG_PROFILE", raising=False)
    monkeypatch.setattr(
        project_connection_native,
        "claude_config_dir_env",
        lambda bridge_dir: {"CLAUDE_CONFIG_DIR": str(bridge_dir / "config")},
    )
    return workspace


def _serve(case: Case, monkeypatch: pytest.MonkeyPatch, asked: list[str]) -> Any:
    """The real key fetch over a fake transport that answers as *case* says."""

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(f"{request.url.scheme}://{request.url.netloc.decode()}")
        if isinstance(case.answer, Exception):
            raise case.answer
        session = request.url.params["session"]
        family = session if session in ("claude", "codex") else "copilot"
        return httpx.Response(200, json={**(case.answer or {}), "family": family})

    if case.server_url is None:
        monkeypatch.delenv("RUNNER_SERVER_URL", raising=False)
    else:
        monkeypatch.setenv("RUNNER_SERVER_URL", case.server_url)

    async def no_sign_in(server_url: str) -> dict[str, str]:
        return {}

    return functools.partial(
        fetch_managed_connection,
        client=httpx.AsyncClient(transport=httpx.MockTransport(answer)),
        environ={RUNNER_TUNNEL_BINDING_TOKEN_ENV_VAR: "binding"},
        auth_headers=no_sign_in,
    )


def _labels(case: Case, family: str) -> dict[str, str]:
    if not case.routed:
        return {}
    return {
        PROJECT_CONNECTION_LABEL_KEY: f"{family}+isolated",
        MANAGED_CONNECTION_LABEL_KEY: "conn-1",
    }


class _StopAtLaunchError(RuntimeError):
    """The terminal registry was reached."""


async def _start_claude(
    case: Case,
    monkeypatch: pytest.MonkeyPatch,
    workspace: Path,
    launch_args: list[str] | None = None,
    agent_spec: AgentSpec | None = None,
) -> Launched:
    launched = Launched()
    monkeypatch.setattr(
        project_connection_native,
        "fetch_managed_connection",
        _serve(case, monkeypatch, launched.asked),
    )
    monkeypatch.setattr(claude_main, "claude_launch_catalog", AsyncMock(return_value=[]))
    monkeypatch.setattr(orchestration, "resolve_cli_binary", lambda _: None)
    monkeypatch.setattr(diagnostics, "ClaudeDebugLogFollower", lambda _: Mock())
    registry = Mock(spec=SessionResourceRegistry)
    registry.client_surface_env.return_value = {}
    registry.launch_required_terminal.side_effect = _StopAtLaunchError()
    snapshot = RunnerSessionInitSnapshot(
        created_at=0,
        updated_at=0,
        workspace=str(workspace),
        labels=_labels(case, "claude"),
        terminal_launch_args=launch_args,
    )
    try:
        await orchestration._auto_create_claude_terminal(
            "claude",
            registry,
            Mock(),
            server_client=AsyncMock(spec=httpx.AsyncClient),
            session_init=RunnerSessionInitEnvelope(
                protocol_version=SESSION_INIT_PROTOCOL_VERSION,
                server_version="test",
                session_id="claude",
                agent_id="agent",
                snapshot=snapshot,
            ),
            auth_token_factory=lambda: None,
            resolve_launch_config=AsyncMock(return_value=None),
            agent_spec=agent_spec,
        )
    except _StopAtLaunchError:
        pass
    except Exception as exc:  # the refusal is what the table compares
        registry.launch_required_terminal.assert_not_awaited()
        launched.refusal = str(exc)
        return launched
    spec = registry.launch_required_terminal.await_args.kwargs["spec"]
    host = dict.fromkeys(_CLAUDE_CREDENTIALS, HOST_KEY)
    child = {k: v for k, v in {**host, **spec.env}.items() if k not in spec.env_unset}
    launched.env = {name: child.get(name) for name in _CLAUDE_NAMES}
    launched.isolated = "CLAUDE_CONFIG_DIR" in child
    launched.argv = tuple(spec.args)
    settings = Path(spec.args[spec.args.index("--settings") + 1])
    launched.process = child
    launched.file = json.loads(settings.read_text(encoding="utf-8"))
    launched.settings = launched.file.get("env") or {}
    return launched


async def _start_codex(
    case: Case, monkeypatch: pytest.MonkeyPatch, workspace: Path, *, resumes: bool = True
) -> Launched:
    launched = Launched()
    built: list[tuple[dict[str, Any], Any]] = []
    fetch = _serve(case, monkeypatch, launched.asked)
    snapshot = {
        "external_session_id": "019e96aa-0be2-7343-8d3b-6f914d6093b2" if resumes else None,
        "labels": _labels(case, "codex"),
    }
    try:
        await launch_codex("codex", snapshot, monkeypatch, fetch=fetch, built=built)
    except Exception as exc:  # the refusal is what the table compares
        assert built == []
        launched.refusal = str(exc)
        return launched
    ((arguments, server),) = built
    launched.env = {
        name: server.env.get(name)
        for name in (*ambient_credentials_to_strip("codex"), CODEX_KEY_ENV)
    }
    launched.isolated = getattr(server, "drop_credential_files", False)
    launched.argv = tuple(arguments["extra_config_overrides"])
    return launched


def _claude_env(**values: str | None) -> dict[str, str | None]:
    return {**dict.fromkeys(_CLAUDE_NAMES), **values}


CLAUDE_ON_THE_KEY = _claude_env(
    ANTHROPIC_API_KEY="",
    # The key helper of the session's settings reads the key from here.
    OMNIGENT_CLAUDE_KEY_CLAUDE=KEY,
    ANTHROPIC_BASE_URL=CLAUDE_GATEWAY,
    ANTHROPIC_MODEL="team-sonnet",
)
# expected refusal, environment, isolated login, pinned settings endpoint
CLAUDE = {
    "no-connection": (None, _claude_env(**dict.fromkeys(_CLAUDE_CREDENTIALS, HOST_KEY)), False),
    "optional": (None, CLAUDE_ON_THE_KEY, True),
    "enforced": (None, CLAUDE_ON_THE_KEY, True),
    "own-login": (
        None,
        _claude_env(
            CLAUDE_CODE_OAUTH_TOKEN=HOST_KEY,
            ANTHROPIC_BASE_URL=CLAUDE_GATEWAY,
            ANTHROPIC_MODEL="team-sonnet",
        ),
        False,
    ),
    "key-missing": (_key_missing("Claude"), {}, False),
    "server-unreachable": (UNREACHABLE, {}, False),
    "fetch-fails": (NOT_FETCHED, {}, False),
    "no-server-address": (NO_SERVER, {}, False),
}


def _assert_key_is_private(
    launched: Launched, caplog: pytest.LogCaptureFixture, *, refused: bool
) -> None:
    """The key is on no command line, log line or error text."""
    assert KEY not in "\n".join(launched.argv)
    assert KEY not in caplog.text
    assert KEY not in (launched.refusal or "")
    assert (launched.refusal is not None) is refused


@pytest.mark.parametrize("name", CASES)
async def test_a_native_claude_launch_per_kind_of_connection(
    name: str,
    runner_host: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    case = CASES[name]
    refusal, env, isolated = CLAUDE[name]

    launched = await _start_claude(case, monkeypatch, runner_host)

    assert (launched.refusal, launched.env, launched.isolated) == (refusal, env, isolated)
    _assert_key_is_private(launched, caplog, refused=refusal is not None)
    assert launched.asked == ([case.server_url] if case.routed and case.server_url else [])
    pinned = launched.settings.get("ANTHROPIC_BASE_URL")
    assert pinned == (CLAUDE_GATEWAY if case.routed and refusal is None else None)
    if name != "own-login":  # that key only names the person; the settings file is private
        assert KEY not in json.dumps(launched.settings)


@pytest.mark.parametrize("name", ["no-connection", "enforced", "own-login"])
async def test_a_sandboxed_agent_reads_the_transcripts_of_the_folder_claude_runs_with(
    name: str, runner_host: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The sandbox a spec gets by default: a job object on Windows, which confines no files."""
    if not IS_WINDOWS:
        # Resolving the policy needs the sandbox's own program; only the folder matters here.
        monkeypatch.setattr(orchestration, "_claude_terminal_sandbox_policy", lambda *_: None)
    sandbox = OSEnvSandboxSpec(type="windows_jobobject" if IS_WINDOWS else "linux_bwrap")
    spec = AgentSpec(
        spec_version=1, name="agent", os_env=OSEnvSpec(type="caller_process", sandbox=sandbox)
    )

    launched = await _start_claude(CASES[name], monkeypatch, runner_host, agent_spec=spec)

    assert launched.refusal is None
    root = claude_bridge.sandboxed_transcript_root(
        claude_bridge.bridge_dir_for_bridge_id("claude")
    )
    if IS_WINDOWS:
        assert root is None
    else:
        person = str(runner_host.parent / "person")
        config = launched.process.get("CLAUDE_CONFIG_DIR", person)
        assert root is not None and root.parent == Path(str(config)) / "projects"


CODEX_ON_THE_KEY = {
    "OPENAI_API_KEY": None,
    "CODEX_API_KEY": None,
    "OPENAI_BASE_URL": None,
    CODEX_KEY_ENV: KEY,
}
# expected refusal, environment, isolated login, gateway of the provider override
CODEX: dict[str, tuple[str | None, dict[str, str | None], bool, str | None]] = {
    "no-connection": (
        None,
        {**CODEX_ON_THE_KEY, "OPENAI_API_KEY": "host-key", CODEX_KEY_ENV: None},
        False,
        None,
    ),
    "optional": (None, CODEX_ON_THE_KEY, True, GATEWAY),
    "enforced": (None, CODEX_ON_THE_KEY, True, GATEWAY),
    "own-login": (None, CODEX_ON_THE_KEY, False, CODEX_GATEWAY),
    "key-missing": (_key_missing("Codex"), {}, False, None),
    "server-unreachable": (UNREACHABLE, {}, False, None),
    "fetch-fails": (NOT_FETCHED, {}, False, None),
    # Upstream's launch config refuses first, with or without a connection.
    "no-server-address": (
        "RUNNER_SERVER_URL must be set for runner-owned Codex terminals.",
        {},
        False,
        None,
    ),
}


@pytest.mark.parametrize("name", CASES)
async def test_a_native_codex_launch_per_kind_of_connection(
    name: str,
    runner_host: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    case = CASES[name]
    refusal, env, isolated, gateway = CODEX[name]

    launched = await _start_codex(case, monkeypatch, runner_host)

    assert (launched.refusal, launched.env, launched.isolated) == (refusal, env, isolated)
    _assert_key_is_private(launched, caplog, refused=refusal is not None)
    assert launched.asked == ([case.server_url] if case.routed and case.server_url else [])
    assert (f'model_provider="{CODEX_PROVIDER_ID}"' in launched.argv) is (gateway is not None)
    provider = "".join(arg for arg in launched.argv if arg.startswith("model_providers."))
    assert (json.dumps(gateway) in provider) if gateway else not provider
    # The agent's own model reaches the connection as it is.
    assert ('model="gpt-5-default"' in launched.argv) is (gateway is not None)


@pytest.mark.parametrize(
    ("name", "refusal"),
    [
        ("server-unreachable", UNREACHABLE),
        ("fetch-fails", NOT_FETCHED),
        ("no-server-address", NO_SERVER),
    ],
)
async def test_all_six_harnesses_refuse_with_the_same_text(
    name: str, refusal: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    fetch = _serve(CASES[name], monkeypatch, [])
    monkeypatch.setattr(project_connection_native, "fetch_managed_connection", fetch)
    for family, harness in (
        ("copilot", "copilot"),
        ("copilot", "acp"),
        ("claude", "claude-sdk"),
        ("codex", "codex"),
    ):
        labels = routed_labels(family, "conn-1")
        route = await prepare_route(route_request("s1", harness, labels), fetch=fetch)
        request = LaunchRequest(
            LaunchStage.WORKER_SPAWN, harness, harness, "s1", {}, labels=labels, route=route
        )
        with pytest.raises(ProjectConnectionError) as refused:
            spawn_contribution(request)
        assert refused.value.message == refusal, harness

    claude = ClaudeLaunchPlan("s1", routed_labels("claude", "conn-1"))
    codex = CodexLaunchPlan("s1", routed_labels("codex", "conn-1"))
    for launch in (claude.launch_model(None, None), codex.config_overrides(None)):
        with pytest.raises(ProjectConnectionError) as refused:
            await launch
        assert refused.value.message == refusal


@pytest.mark.parametrize(
    ("name", "told"),
    [("no-connection", True), ("own-login", True), ("optional", False), ("enforced", False)],
)
async def test_a_new_codex_session_asks_for_a_sign_in_only_when_it_runs_on_one(
    name: str, told: bool, runner_host: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """On a host without a Codex login, a message sent before the thread starts must wait."""
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "no-codex-login"))
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    waiting = asyncio.get_running_loop().create_future()

    async def wait_for_thread_started(*_client: Any, **_options: Any) -> str:
        waiting.set_result(asyncio.current_task())
        return await asyncio.Future()

    monkeypatch.setattr(codex_app_server.CodexAppServerClient, "connect", AsyncMock())
    monkeypatch.setattr(codex_forwarder, "wait_for_thread_started", wait_for_thread_started)
    launched = await _start_codex(CASES[name], monkeypatch, runner_host, resumes=False)
    assert launched.refusal is None
    discovery = await asyncio.wait_for(waiting, 10)

    bridge_dir = codex_bridge.bridge_dir_for_bridge_id("codex")
    error = codex_bridge.read_bridge_startup_error(bridge_dir)

    discovery.cancel()
    await asyncio.gather(discovery, return_exceptions=True)
    assert ("Codex is not signed in" in (error or "")) is told
