"""Fork tests: readiness, launch check, start and version of any configured ACP agent.

The agents are real programs in a folder on ``PATH`` and the config is a real file, so the
installed readiness map, the host's periodic check and the version report run unchanged.
"""

from __future__ import annotations

import asyncio
import logging
import os
import sys
from pathlib import Path

import psutil
import pytest
import yaml

from omnigent import _platform
from omnigent._fork import patches
from omnigent.host import connect
from omnigent.inner import acp_models
from omnigent.inner.acp_executor import AcpAgentConfig, AcpExecutor
from omnigent.inner.copilot_cli_agent import is_copilot_command
from omnigent.onboarding import (
    copilot_cli_login,
    fork_acp_readiness,
    fork_copilot_install,
    fork_harness_cli,
    harness_install,
    harness_readiness,
    harness_report,
)
from omnigent.windows_exec import NO_CWD_SEARCH
from tests._helpers.polling import poll_until

patches.install()

_PRINTS_A_VERSION = "print('example-agent 4.5.6')"
# Answers the handshake, and lists its own arguments as the models it offers.
_ANSWERS = """
import json, sys
for line in sys.stdin:
    request = json.loads(line)
    models = [{"modelId": f"{i}:{arg}", "name": arg} for i, arg in enumerate(sys.argv[1:])]
    result = {"protocolVersion": 1, "sessionId": "s", "models": {"availableModels": models}}
    print(json.dumps({"jsonrpc": "2.0", "id": request.get("id"), "result": result}), flush=True)
"""
_windows_only = pytest.mark.skipif(os.name != "nt", reason="only Windows runs batch files")


@pytest.fixture(autouse=True)
def bin_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The only folder programs are found in; its name has a space."""
    folder = tmp_path / "my agents"
    folder.mkdir()
    monkeypatch.setenv("PATH", str(folder))
    monkeypatch.setenv("OMNIGENT_CONFIG_HOME", str(tmp_path))
    monkeypatch.setattr(_platform, "_cli_fallback_dirs", tuple)
    monkeypatch.setattr(copilot_cli_login, "copilot_program_login", lambda: "login")
    monkeypatch.setattr(fork_acp_readiness, "_logged", set())
    connect._invalidate_quick_probe_cache()
    return folder


def _install(folder: Path, name: str, source: str = _PRINTS_A_VERSION) -> Path:
    """Put a program that runs Python *source* in *folder*: a ``.cmd`` on Windows."""
    script = folder / f"{name}.py"
    script.write_text(source, encoding="utf-8")
    if os.name == "nt":
        program = folder / f"{name}.cmd"
        program.write_text(f'@"{sys.executable}" "{script}" %*\n', encoding="utf-8")
    else:
        program = folder / name
        program.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script}" "$@"\n')
        program.chmod(0o755)
    return program


def _configure(tmp_path: Path, *commands: str, **fields: object) -> None:
    """Write a config with agents named ``Agent 0``, ``Agent 1``, ... for *commands*."""
    agents = [{"name": f"Agent {i}", "command": c, **fields} for i, c in enumerate(commands)]
    (tmp_path / "config.yaml").write_text(yaml.safe_dump({"acp": {"agents": agents}}))


def _acp_map() -> dict[str, object]:
    return {
        harness: state
        for harness, state in harness_readiness.configured_harness_map().items()
        if harness.startswith("acp:")
    }


def test_each_agent_is_ready_only_when_its_own_program_is_installed(
    tmp_path: Path, bin_dir: Path
) -> None:
    program = _install(bin_dir, "example-agent")
    installed = ("example-agent --acp", f'"{program}" --acp', f"'{program}'")
    missing = ("other-agent --acp", f'"{program}x" --acp')
    _configure(tmp_path, *installed, *missing, '"unbalanced')

    states = _acp_map()

    assert states == {
        **{f"acp:agent-{i}": True for i in range(3)},
        **{f"acp:agent-{i}": "binary-missing" for i in range(3, 5)},
        "acp:agent-5": False,
        "acp:copilot-cli": "binary-missing",
    }
    for harness, state in states.items():
        assert harness_readiness.harness_is_configured(harness) is (state is True)
    assert harness_readiness.harness_is_configured("acp:not-in-the-config") is False


def test_vscodes_launcher_is_not_the_program_of_any_agent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    launcher = tmp_path / "copilot-shim"
    launcher.mkdir()
    _install(launcher, "copilot")
    monkeypatch.setenv("PATH", str(launcher))
    _configure(tmp_path, "copilot --acp")

    assert _acp_map()["acp:copilot-cli"] == "binary-missing"
    assert harness_install.harness_cli_binary("acp:copilot-cli") is None
    assert harness_report.harness_cli_version_probe("acp:copilot-cli") == (False, None)


@pytest.mark.parametrize("installed", [False, True], ids=["missing", "installed"])
def test_the_map_reports_the_built_in_agent_beside_a_configured_one(
    tmp_path: Path, bin_dir: Path, installed: bool
) -> None:
    _install(bin_dir, "example-agent")
    if installed:
        _install(bin_dir, "copilot")
    _configure(tmp_path, "example-agent")

    assert _acp_map() == {
        "acp:agent-0": True,
        "acp:copilot-cli": installed or "binary-missing",
    }


def _others() -> dict[str, object]:
    states = harness_readiness.configured_harness_map()
    return {name: state for name, state in states.items() if not name.startswith("acp")}


@pytest.mark.parametrize("installed", [False, True], ids=["missing", "installed"])
def test_the_periodic_check_starts_no_full_probe_and_no_agent(
    tmp_path: Path, bin_dir: Path, monkeypatch: pytest.MonkeyPatch, installed: bool
) -> None:
    for name in ("example-agent", "copilot") if installed else ():
        _install(bin_dir, name)
    _configure(tmp_path, "example-agent --acp")
    started: list[object] = []
    # Only the version of Copilot is asked for, as of every program with an oldest version.
    monkeypatch.setattr(
        harness_install, "_harness_cli_version_string", lambda *_a, **_kw: "1.0.129"
    )
    monkeypatch.setattr(harness_install, "run_isolated", lambda args, **_kw: started.append(args))
    published = _acp_map()
    assert set(published.values()) == {installed or "binary-missing"}

    for _ in range(3):
        connect._invalidate_quick_probe_cache()
        assert connect._unavailable_harness_became_ready(published) is False

    assert started == []


def test_an_unreadable_block_is_unconfigured_and_logged_once_per_change(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    _configure(tmp_path, "example-agent", omnigent_mcp="yes")

    with caplog.at_level(logging.WARNING, logger=fork_acp_readiness.__name__):
        for _ in range(3):
            assert _acp_map() == {"acp:copilot-cli": False}
            assert harness_readiness.harness_is_configured("acp:copilot-cli") is False
        assert [record.getMessage() for record in caplog.records] == [
            "The ACP agents in the config cannot be read: acp agent omnigent_mcp must be a boolean"
        ]
        _configure(tmp_path, "example-agent", env_passthrough=["TOKEN=example-secret"])
        assert _acp_map() == {"acp:copilot-cli": False}

    assert len(caplog.records) == 2
    assert "example-secret" not in caplog.text


def _report() -> dict[str, harness_report.HarnessReportRow]:
    return {row.harness: row for row in harness_report.build_harness_report()}


def test_a_bad_entry_is_named_and_leaves_the_other_harnesses_their_state(
    tmp_path: Path, bin_dir: Path
) -> None:
    _install(bin_dir, "copilot")
    _configure(tmp_path, "example-agent")
    others = _others()

    _configure(tmp_path, "example-agent", env_passthrough=["TOKEN=example-secret"])

    assert others and _others() == others
    reason = (
        'The agent "Agent 0" in config.yaml on this host: fix its env_passthrough setting there.'
    )
    assert _report()["acp:copilot-cli"].cannot_start == reason
    assert fork_acp_readiness.acp_start("acp:agent-0").reason == reason


def test_the_report_shows_the_version_of_every_configured_agent(
    tmp_path: Path, bin_dir: Path
) -> None:
    _install(bin_dir, "example-agent")
    _install(bin_dir, "copilot", "print('GitHub Copilot CLI 1.2.3.')")
    _configure(tmp_path, "example-agent --acp", "other-agent")

    rows = _report()

    assert (rows["acp:agent-0"].display, rows["acp:agent-0"].installed_version) == (
        "Agent 0",
        "4.5.6",
    )
    assert rows["acp:agent-0"].can_update is False
    assert rows["acp:agent-1"].status == "missing"
    assert rows["acp:copilot-cli"].installed_version == "1.2.3"


@_windows_only
def test_a_version_check_runs_no_program_from_the_current_folder(
    tmp_path: Path, bin_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # An npm shim starts a bare ``node``, which cmd looks for in the current folder first.
    _install(bin_dir, "node", _PRINTS_A_VERSION)
    (bin_dir / "example-agent.cmd").write_text("@node %*\n", encoding="utf-8")
    current = tmp_path / "workspace"
    current.mkdir()
    (current / "node.cmd").write_text("@echo 9.9.9\n", encoding="utf-8")
    _configure(tmp_path, "example-agent")
    monkeypatch.chdir(current)
    # Agent shells set this, which hides a check that does not set it itself.
    monkeypatch.delenv(NO_CWD_SEARCH, raising=False)

    assert _report()["acp:agent-0"].installed_version == "4.5.6"


def test_a_program_that_ignores_the_version_flag_is_stopped(
    tmp_path: Path, bin_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pid_file = tmp_path / "pid"
    _install(
        bin_dir,
        "example-agent",
        "import os, pathlib, time\n"
        f"pathlib.Path({str(pid_file)!r}).write_text(str(os.getpid()))\n"
        "time.sleep(120)\n",
    )
    _configure(tmp_path, "example-agent")
    monkeypatch.setattr(harness_install, "READINESS_CLI_PROBE_TIMEOUT_S", 5.0)

    row = _report()["acp:agent-0"]

    assert (row.status, row.installed_version) == ("unknown", None)
    pid = int(pid_file.read_text())
    poll_until(lambda: not psutil.pid_exists(pid), timeout_s=10)


def _started_with(command: str) -> list[str]:
    """Start the agent as the model list does and return the arguments that reached it."""
    config = AcpAgentConfig(command=command, name="Agent", omnigent_mcp=False)
    rows = asyncio.run(acp_models._probe(config))
    return [str(row["id"]).partition(":")[2] for row in rows]


@pytest.mark.parametrize("folder", ["path", "install-folder", "nowhere"])
@pytest.mark.parametrize("full_name", [False, True], ids=["bare", "full-name"])
def test_an_agent_is_ready_exactly_when_it_starts(
    tmp_path: Path, bin_dir: Path, monkeypatch: pytest.MonkeyPatch, folder: str, full_name: bool
) -> None:
    off_path = tmp_path / "install folder"
    off_path.mkdir()
    monkeypatch.setattr(_platform, "_cli_fallback_dirs", lambda: (off_path,))
    program = _install(bin_dir if folder == "path" else off_path, "example-agent", _ANSWERS)
    if folder == "nowhere":
        program.unlink()
    command = f"{program.name if full_name else 'example-agent'} --acp"
    _configure(tmp_path, command)

    if folder == "nowhere":
        assert _acp_map()["acp:agent-0"] == "binary-missing"
        with pytest.raises(FileNotFoundError):
            _started_with(command)
    else:
        assert _acp_map()["acp:agent-0"] is True
        assert _started_with(command) == ["--acp"]


def test_a_path_a_full_name_and_a_missing_name_are_started_as_written(bin_dir: Path) -> None:
    program = _install(bin_dir, "example-agent")

    for name in (str(program), program.name, "other-agent"):
        assert AcpExecutor(AcpAgentConfig(command=f'"{name}"'))._argv == [name]


@_windows_only
def test_arguments_reach_a_batch_agent_unchanged(bin_dir: Path) -> None:
    _install(bin_dir, "example-agent", _ANSWERS)
    arguments = ["two words", "it's", "a,b;c=d", "", "*", "~", "C:\\Example (x86)\\a b\\"]

    command = " ".join(["example-agent", *(f'"{argument}"' for argument in arguments)])

    assert _started_with(command) == arguments


@_windows_only
@pytest.mark.parametrize(
    "argument",
    ["a&b", '"a & b"', "%PATH%", '"%PATH% b"', "a^b", "!a!", "a|b", "a>b", "a<b", "a)b", 'a="b"'],
)
def test_an_argument_cmd_would_act_on_is_refused(
    tmp_path: Path, bin_dir: Path, caplog: pytest.LogCaptureFixture, argument: str
) -> None:
    _install(bin_dir, "example-agent", _ANSWERS)
    command = f"example-agent --token=example-secret {argument}"
    _configure(tmp_path, command)

    with pytest.raises(ValueError, match="batch file"):
        AcpExecutor(AcpAgentConfig(command=command))
    for _ in range(2):
        assert _acp_map()["acp:agent-0"] is False

    messages = [r.getMessage() for r in caplog.records if r.name == fork_acp_readiness.__name__]
    assert len(messages) == 1
    assert "'Agent 0' cannot start: its program is a batch file" in messages[0]
    assert "example-secret" not in caplog.text


@_windows_only
def test_a_batch_file_whose_folder_cmd_would_split_is_refused(tmp_path: Path) -> None:
    folder = tmp_path / "a&b"
    folder.mkdir()
    program = _install(folder, "example-agent", _ANSWERS)

    with pytest.raises(ValueError, match="batch file"):
        AcpExecutor(AcpAgentConfig(command=str(program)))


@pytest.mark.parametrize("relative_path_entry", [False, True])
@pytest.mark.parametrize("full_name", [False, True], ids=["bare", "full-name"])
def test_a_program_planted_in_the_workspace_is_not_started(
    tmp_path: Path,
    bin_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    full_name: bool,
    relative_path_entry: bool,
) -> None:
    program = _install(bin_dir, "example-agent", _ANSWERS)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    planted = _install(workspace, "example-agent", "raise SystemExit('planted')")
    if relative_path_entry:
        monkeypatch.setenv("PATH", os.pathsep.join([".", str(bin_dir)]))
    elif os.name == "nt":
        # An npm shim starts its runtime by the bare name.
        runtime = _install(bin_dir, "example-runtime", _ANSWERS)
        program.write_text(f"@{runtime.stem} %*\n", encoding="utf-8")
        planted.with_name(runtime.name).write_text("@exit 1\n", encoding="utf-8")
    monkeypatch.chdir(workspace)
    executor = AcpExecutor(
        AcpAgentConfig(command=f"{program.name if full_name else program.stem} --acp"),
        cwd=str(workspace),
    )

    async def initialize() -> None:
        try:
            await executor._start_process()
            await executor._ensure_initialized()
        finally:
            await executor.close()

    asyncio.run(initialize())

    assert executor._initialized


def test_the_built_in_copilot_agent_starts_by_its_full_path(bin_dir: Path) -> None:
    _install(bin_dir, "copilot", _ANSWERS)
    agent = fork_copilot_install.default_copilot_cli_agent()

    assert agent is not None
    assert is_copilot_command(agent.command)
    assert _started_with(agent.command) == ["--acp"]


@_windows_only
@pytest.mark.parametrize("folder", ["R&D", "n(1)", "a^b", "100%"])
def test_the_built_in_copilot_agent_is_not_ready_where_its_batch_file_cannot_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, folder: str
) -> None:
    (tmp_path / folder).mkdir()
    _install(tmp_path / folder, "copilot", _ANSWERS)
    monkeypatch.setenv("PATH", str(tmp_path / folder))
    agent = fork_copilot_install.default_copilot_cli_agent()

    assert agent is not None
    with pytest.raises(ValueError, match="batch file"):
        _started_with(agent.command)
    assert _acp_map()["acp:copilot-cli"] is False
    assert harness_readiness.harness_is_configured("acp:copilot-cli") is False
    assert "batch file" in (_report()["acp:copilot-cli"].cannot_start or "")


def test_the_version_of_a_runner_is_not_the_version_of_its_agent(
    tmp_path: Path, bin_dir: Path
) -> None:
    commands = ("npx -y agent", "uvx agent", "python3.12 -m agent", "node agent.js", "gh agent")
    for command in commands:
        _install(bin_dir, command.split()[0], "print('9.9.9')")
    _install(bin_dir, "nodegent")
    _configure(tmp_path, *commands, "nodegent")

    rows = _report()

    for i in range(len(commands)):
        assert _acp_map()[f"acp:agent-{i}"] is True
        row = rows[f"acp:agent-{i}"]
        assert (row.status, row.installed_version) == ("unknown", None)
    assert rows[f"acp:agent-{len(commands)}"].installed_version == "4.5.6"


def test_a_copilot_that_a_runner_fetches_is_listed_with_the_reason_it_cannot_start(
    tmp_path: Path, bin_dir: Path
) -> None:
    _install(bin_dir, "npx")
    _configure(tmp_path, "npx -y @github/copilot@1.0.129 --acp")

    (row,) = [row for name, row in _report().items() if name.startswith("acp:copilot-cli--")]

    assert _acp_map()[row.harness] is False
    assert "use `copilot --acp` as the command" in (row.cannot_start or "")


def test_a_relative_program_path_is_unconfigured_wherever_it_is_looked_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    (tmp_path / "tools").mkdir()
    program = _install(tmp_path / "tools", "example-agent", _ANSWERS)
    monkeypatch.chdir(tmp_path)
    command = f'"{os.path.join("tools", program.name)}" --token=example-secret'
    _configure(tmp_path, command)

    assert _acp_map()["acp:agent-0"] is False
    assert "relative path" in (_report()["acp:agent-0"].cannot_start or "")
    assert "relative path" in harness_install.harness_setup_hint("acp:agent-0")
    assert "'Agent 0' cannot start: its program is a relative path" in caplog.text
    assert "example-secret" not in caplog.text
    if os.name == "nt":
        with pytest.raises(ValueError, match="relative path"):
            _started_with(command)


def test_a_launch_with_an_inference_binding_also_finds_a_missing_program(
    tmp_path: Path, bin_dir: Path
) -> None:
    _install(bin_dir, "example-agent")
    _configure(tmp_path, "example-agent", "other-agent")

    assert harness_install.missing_harness_cli("acp:agent-0") is None
    # A sub-agent can bring its own command under a name the config does not list.
    assert harness_install.missing_harness_cli("acp:not-in-the-config") is None
    missing = harness_install.missing_harness_cli("acp:agent-1")
    assert missing is not None
    assert missing.install_hint == "its program is not installed on that host"
    assert harness_install.harness_setup_hint("acp:agent-1") == missing.install_hint
    # An agent that was deleted: `omni setup` cannot bring it back.
    removed = harness_install.harness_setup_hint("acp:not-in-the-config")
    assert "add it again under Settings > Harnesses, or start a new chat" in removed


@pytest.mark.parametrize("stream", ["stdout", "stderr"])
def test_a_version_check_reads_a_limited_amount_of_endless_output(
    tmp_path: Path, bin_dir: Path, monkeypatch: pytest.MonkeyPatch, stream: str
) -> None:
    kept: list[bytearray] = []
    read = fork_harness_cli._read_and_close
    monkeypatch.setattr(
        fork_harness_cli,
        "_read_and_close",
        lambda pipe_fd, output: (kept.append(output), read(pipe_fd, output)),
    )
    _install(bin_dir, "example-agent", f"import sys\nwhile True: sys.{stream}.write('x' * 65536)")
    _configure(tmp_path, "example-agent")

    row = _report()["acp:agent-0"]

    assert (row.status, row.installed_version) == ("unknown", None)
    assert 0 < max(map(len, kept)) < 2 * fork_harness_cli._MAX_PROBE_OUTPUT_BYTES
