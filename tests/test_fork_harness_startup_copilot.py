"""Copilot launch settings (``omnigent._fork.harness_startup_copilot``), unit and route level."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI

from omnigent import _platform
from omnigent._fork.acp_launch_settings import VALUE_NOT_SHOWN
from omnigent.host import harness_startup as startup
from omnigent.host.frames import CAP_HARNESS_STARTUP
from omnigent.onboarding import acp_auth, copilot_auth, fork_copilot_install
from omnigent.server.routes import harness_startup as route

HOST_ID = "0000000000000000000000000000beef"
PASSTHROUGH_NAME = "EXAMPLE_PROVIDER_KEY"
PASSTHROUGH_SECRET = "example-secret-value"


def _write_executable(directory: Path, name: str) -> Path:
    """Create an executable the PATH lookup finds on this platform (``.cmd`` on Windows)."""
    directory.mkdir(parents=True, exist_ok=True)
    file_name = f"{name}.cmd" if os.name == "nt" else name
    path = directory / file_name
    path.write_text("@echo off\n" if os.name == "nt" else "#!/bin/sh\n")
    path.chmod(0o755)
    return path


@pytest.fixture
def copilot_env(monkeypatch, tmp_path):
    """Isolate config, PATH and fallback install dirs; return the mutable runner environment."""
    config: dict[str, object] = {}
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    runner_env: dict[str, str] = {"PATH": str(bin_dir), PASSTHROUGH_NAME: PASSTHROUGH_SECRET}
    monkeypatch.setattr(acp_auth, "load_config", lambda: config)
    monkeypatch.setattr(_platform, "_cli_fallback_dirs", list)
    monkeypatch.setattr(
        "omnigent.host.connect._build_runner_env", lambda environ, **_: dict(runner_env)
    )
    monkeypatch.setattr(copilot_auth, "copilot_sdk_installed", lambda: False)
    return SimpleNamespace(config=config, bin_dir=bin_dir, env=runner_env)


def _configure_copilot_cli(config: dict[str, object], command: str, env_passthrough=()) -> None:
    config["acp"] = {
        "agents": [
            {
                "name": "Copilot CLI",
                "command": command,
                "env_passthrough": list(env_passthrough),
            }
        ]
    }


def test_supported_harnesses_add_copilot_without_dropping_native():
    supported = startup.SUPPORTED_HARNESSES
    assert {"claude-native", "codex-native"} <= supported
    assert {"copilot", "copilot-native", "acp:copilot-cli"} <= supported


def test_route_canonicalization_keeps_every_acp_slug():
    canonicalize = route.canonicalize_harness
    assert canonicalize("acp:copilot-cli") == "acp:copilot-cli"
    assert canonicalize("acp:goose") == "acp:goose"
    assert canonicalize("copilot") == "copilot"
    assert canonicalize("pi-native") == "pi-native"


@pytest.mark.parametrize(
    ("harness", "accepted"),
    [
        ("acp:goose", True),
        ("acp:Not_A_Slug", False),
        ("acp:" + "a" * 49, False),
        ("grok", True),
        ("gemini-native", False),
    ],
)
def test_supported_harnesses_accept_acp_slugs_by_shape(harness, accepted):
    assert (harness in startup.SUPPORTED_HARNESSES) is accepted


def test_acp_configured_hides_arguments_and_passthrough_values(copilot_env):
    exe = _write_executable(copilot_env.bin_dir, "copilot")
    _configure_copilot_cli(copilot_env.config, "copilot --acp", (PASSTHROUGH_NAME,))

    result = startup.describe_harness_startup("acp:copilot-cli")

    assert result.command == "copilot"
    # Windows PATHEXT may return the suffix in another case, so compare case-folded paths.
    assert os.path.normcase(result.resolved_path or "") == os.path.normcase(str(exe))
    assert result.command_source == "config"
    assert result.arg_count == 1
    assert result.args is result.configured_command is result.configured_args is None
    assert result.environment is not None
    assert result.environment.inherit is False
    assert result.environment.variables == {PASSTHROUGH_NAME: VALUE_NOT_SHOWN}
    assert PASSTHROUGH_SECRET not in result.model_dump_json()


def test_acp_configured_with_an_empty_argv_is_refused_like_any_acp_agent(copilot_env, monkeypatch):
    # Upstream's ACP description guards an empty argv; the fork must not index it.
    _configure_copilot_cli(copilot_env.config, "copilot --acp")
    # A module that this imports for the first time would keep the stand-in below.
    startup.describe_harness_startup("acp:copilot-cli")
    monkeypatch.setattr("omnigent.native.shell.split_command", lambda *_a, **_k: [])

    with pytest.raises(ValueError):
        startup.describe_harness_startup("acp:copilot-cli")


@pytest.mark.parametrize("harness", ["acp:copilot-cli", "copilot-native"])
def test_unconfigured_reports_the_program_that_the_variable_names(
    copilot_env, monkeypatch, harness
):
    exe = str(_write_executable(copilot_env.bin_dir / "other", "copilot"))
    monkeypatch.setenv("OMNIGENT_COPILOT_PATH", exe)

    result = startup.describe_harness_startup(harness)

    assert (result.command, result.command_source) == (exe, "env")
    assert os.path.normcase(result.resolved_path or "") == os.path.normcase(exe)


def test_acp_unconfigured_reports_the_default_command(copilot_env):
    result = startup.describe_harness_startup("acp:copilot-cli")

    assert result.command == "copilot"
    assert result.args == ["--acp"]
    assert result.command_source == "default"
    assert result.configured_command is None
    assert result.configured_args == []
    assert result.resolved_path is None
    assert result.environment is not None
    assert result.environment.variables == {}


@pytest.mark.parametrize("harness", ["copilot-native", "native-copilot", "github-copilot-native"])
def test_terminal_reports_the_program_that_its_start_runs(copilot_env, monkeypatch, harness):
    from omnigent.harnesses.copilot_native.main import resolve_copilot_executable

    _write_executable(copilot_env.bin_dir, "copilot")
    monkeypatch.setenv("PATH", str(copilot_env.bin_dir))
    monkeypatch.delenv("OMNIGENT_COPILOT_PATH", raising=False)

    result = startup.describe_harness_startup(harness)

    assert result.resolved_path == resolve_copilot_executable()
    # The same answer as an unconfigured Claude Code or Codex gives.
    assert result.model_dump(exclude={"resolved_path"}) == {
        "command": "copilot",
        "command_source": "default",
        "arg_count": 0,
        "args": [],
        "configured_command": None,
        "configured_args": [],
        "environment": {"inherit": True, "variables": {}, "unset": []},
    }


def test_terminal_reports_the_program_and_arguments_of_the_config(
    copilot_env, monkeypatch, tmp_path
):
    from omnigent.harnesses.copilot_native.main import resolve_copilot_executable

    own = _write_executable(tmp_path / "own", "my-copilot")
    monkeypatch.delenv("OMNIGENT_COPILOT_PATH", raising=False)
    monkeypatch.setenv("OMNIGENT_CONFIG_HOME", str(tmp_path / "config"))
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "config.yaml").write_text(
        f"harness: {{copilot-native: {{command: '{own}', args: [--no-color]}}}}\n"
    )

    result = startup.describe_harness_startup("copilot-native")

    assert result.resolved_path == resolve_copilot_executable()
    assert (result.command, result.configured_command) == (str(own), str(own))
    assert (result.command_source, result.arg_count) == ("config", 1)
    assert result.args == result.configured_args == ["--no-color"]
    # Only the terminal has these settings, and the variable still wins over the command.
    assert startup.describe_harness_startup("acp:copilot-cli").command == "copilot"
    monkeypatch.setenv("OMNIGENT_COPILOT_PATH", "other")
    result = startup.describe_harness_startup("copilot-native")
    assert (result.command, result.command_source) == ("other", "env")


@pytest.mark.parametrize(
    ("home", "expected"), [("", ""), ("own", "{here}/own"), ("~/own", "{user}/own")]
)
def test_host_and_runner_read_the_same_relative_copilot_home(
    monkeypatch, tmp_path, home: str, expected: str
):
    """A runner starts in the folder of its session, so the host resolves the name."""
    from omnigent.harnesses.copilot_native.bridge import copilot_home
    from omnigent.host import connect

    here, user = tmp_path / "here", tmp_path / "user"
    here.mkdir()
    monkeypatch.chdir(here)
    monkeypatch.setenv("HOME", str(user))
    monkeypatch.setenv("USERPROFILE", str(user))
    monkeypatch.setenv("COPILOT_HOME", home)

    env = connect._build_runner_env(
        os.environ, server_url="", runner_id="", binding_token="", workspace="", parent_pid=0
    )

    assert Path(env["COPILOT_HOME"]) == Path(expected.format(here=here, user=user))
    if home:
        assert copilot_home().absolute() == Path(env["COPILOT_HOME"])


def test_terminal_without_its_program_reports_no_resolved_path(copilot_env, monkeypatch):
    monkeypatch.setenv("OMNIGENT_COPILOT_PATH", str(copilot_env.bin_dir / "missing"))

    result = startup.describe_harness_startup("copilot-native")

    assert (result.command_source, result.resolved_path) == ("env", None)


def test_every_form_answers_with_the_fields_of_claude_code(copilot_env, monkeypatch):
    monkeypatch.setattr(startup, "load_global_config", dict)
    fields = startup.describe_harness_startup("claude-native").model_dump().keys()

    for harness in ("copilot-native", "copilot", "acp:copilot-cli"):
        assert startup.describe_harness_startup(harness).model_dump().keys() >= fields
    _configure_copilot_cli(copilot_env.config, "copilot --acp")
    assert startup.describe_harness_startup("acp:copilot-cli").model_dump().keys() >= fields


def test_acp_missing_executable_reports_no_resolved_path(copilot_env):
    _configure_copilot_cli(copilot_env.config, "copilot --acp")

    result = startup.describe_harness_startup("acp:copilot-cli")

    assert result.command_source == "config"
    assert result.resolved_path is None


def test_sdk_not_installed_reports_the_package_as_the_missing_command(copilot_env):
    # The default fixture leaves the SDK uninstalled.
    result = startup.describe_harness_startup("copilot")

    assert result.command == "microsoft-copilot-sdk"
    assert result.resolved_path is None
    assert result.command_source == "default"
    assert result.environment is not None
    assert result.environment.inherit is True


def test_sdk_reports_the_runtime_that_it_downloaded(copilot_env, monkeypatch, tmp_path):
    # The SDK is an optional extra, so a stand-in answers for its download.
    download = SimpleNamespace(get_cached_cli_path=lambda: str(tmp_path / "copilot.exe"))
    monkeypatch.setitem(sys.modules, "copilot", SimpleNamespace(_cli_download=download))
    monkeypatch.setitem(sys.modules, "copilot._cli_download", download)
    monkeypatch.setattr(copilot_auth, "copilot_sdk_installed", lambda: True)
    monkeypatch.setattr(fork_copilot_install, "copilot_sdk_is_installed", lambda: True)

    result = startup.describe_harness_startup("copilot")

    assert (result.command, result.command_source) == ("copilot", "default")
    assert result.resolved_path == str(tmp_path / "copilot-runtime.exe")


def test_sdk_before_its_download_reports_no_resolved_path(copilot_env, monkeypatch):
    monkeypatch.setattr(copilot_auth, "copilot_sdk_installed", lambda: True)
    monkeypatch.setattr(fork_copilot_install, "copilot_sdk_is_installed", lambda: False)

    result = startup.describe_harness_startup("copilot")

    assert result.command == "copilot"
    assert result.command_source == "default"
    assert result.resolved_path is None


def test_sdk_runtime_override_reports_the_env_source(copilot_env, monkeypatch):
    monkeypatch.setattr(copilot_auth, "copilot_sdk_installed", lambda: True)
    runtime = _write_executable(copilot_env.bin_dir.parent / "runtime", "copilot-runtime")
    copilot_env.env["COPILOT_CLI_PATH"] = str(runtime)

    result = startup.describe_harness_startup("copilot")

    assert result.command_source == "env"
    assert os.path.normcase(result.command) == os.path.normcase(str(runtime))
    assert os.path.normcase(result.resolved_path or "") == os.path.normcase(str(runtime))


@pytest.mark.parametrize("harness", ["acp", "acp:copilot"])
def test_other_copilot_spellings_stay_unsupported(copilot_env, harness):
    with pytest.raises(ValueError):
        startup.describe_harness_startup(harness)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "harness,expected_command",
    [
        ("copilot", "microsoft-copilot-sdk"),
        ("acp:copilot-cli", "copilot"),
        ("copilot-native", "copilot"),
        ("github-copilot-native", "copilot"),
    ],
)
async def test_route_answers_200_for_copilot_harnesses(
    copilot_env, monkeypatch, harness, expected_command
):
    monkeypatch.setattr(route, "resolve_host_owner", lambda **_: None)
    conn = SimpleNamespace(
        hello=SimpleNamespace(capabilities=[CAP_HARNESS_STARTUP]), pending_harness_startup={}
    )

    def answer_from_host(_conn, _text: str) -> None:
        # The host reply is the upstream describer's result for the requested harness.
        future = next(iter(conn.pending_harness_startup.values()))
        future.set_result(startup.describe_harness_startup(harness))

    registry = SimpleNamespace(get=lambda host_id: conn, send_text=answer_from_host)
    app = FastAPI()
    app.include_router(
        route.create_harness_startup_router(registry, SimpleNamespace(), auth_provider=None),
        prefix="/v1",
    )
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get(f"/v1/hosts/{HOST_ID}/harnesses/{harness}/startup")

    assert response.status_code == 200
    body = response.json()
    assert body["command_source"] == "default"
    assert body["command"] == expected_command


def test_copilot_cli_reports_the_relay_name_it_offers(copilot_env):
    result = startup.describe_harness_startup("acp:copilot-cli")

    assert result.session_mcp_servers == ["omnigent"]


def test_copilot_cli_entry_that_opts_out_of_the_relay_offers_none(copilot_env):
    _configure_copilot_cli(copilot_env.config, "copilot --acp")
    copilot_env.config["acp"]["agents"][0]["omnigent_mcp"] = False

    result = startup.describe_harness_startup("acp:copilot-cli")

    assert result.session_mcp_servers == []


def _route_app(registry) -> FastAPI:
    app = FastAPI()
    app.include_router(
        route.create_harness_startup_router(registry, SimpleNamespace(), auth_provider=None),
        prefix="/v1",
    )
    return app


@pytest.mark.asyncio
async def test_route_passes_an_acp_slug_only_this_server_lacks_to_the_host(monkeypatch):
    """A slug only the host defines still reaches the host, not the server's config."""
    monkeypatch.setattr(route, "resolve_host_owner", lambda **_: None)

    def unexpected_server_lookup(harness: str) -> bool:
        raise AssertionError("the server must not resolve acp: slugs against its own config")

    monkeypatch.setattr(acp_auth, "resolve_acp_agent", unexpected_server_lookup)
    host_answer = startup.HarnessStartup(
        command="host-only-agent", resolved_path=None, command_source="config", arg_count=0
    )
    sent: list[str] = []

    def answer_from_host(conn, _text: str) -> None:
        sent.append(_text)
        next(iter(conn.pending_harness_startup.values())).set_result(host_answer)

    conn = SimpleNamespace(
        hello=SimpleNamespace(capabilities=[CAP_HARNESS_STARTUP]), pending_harness_startup={}
    )
    registry = SimpleNamespace(get=lambda host_id: conn, send_text=answer_from_host)
    transport = httpx.ASGITransport(app=_route_app(registry))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get(f"/v1/hosts/{HOST_ID}/harnesses/acp:host-only-agent/startup")

    assert response.status_code == 200
    assert response.json()["command"] == "host-only-agent"
    assert len(sent) == 1 and "acp:host-only-agent" in sent[0]


@pytest.mark.asyncio
async def test_route_rejects_a_malformed_acp_slug_without_asking_the_host(monkeypatch):
    monkeypatch.setattr(route, "resolve_host_owner", lambda **_: None)
    conn = SimpleNamespace(
        hello=SimpleNamespace(capabilities=[CAP_HARNESS_STARTUP]), pending_harness_startup={}
    )
    sent: list[str] = []
    registry = SimpleNamespace(get=lambda host_id: conn, send_text=lambda c, t: sent.append(t))
    transport = httpx.ASGITransport(app=_route_app(registry))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get(f"/v1/hosts/{HOST_ID}/harnesses/acp:Not_A_Slug/startup")

    assert response.status_code == 404
    assert sent == []
