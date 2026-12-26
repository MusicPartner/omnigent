"""Native Copilot's terminal starts only when its tool calls go to the policies."""

from __future__ import annotations

import asyncio
import os
import subprocess
from collections.abc import Awaitable, Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from omnigent._fork import copilot_native_policy
from omnigent.errors import OmnigentError
from omnigent.harnesses.claude_native import bridge as relay_bridge
from omnigent.harnesses.copilot_native import bridge, main
from omnigent.inner import datamodel
from omnigent.inner.datamodel import TerminalEnvSpec
from omnigent.runner.native import orchestration
from omnigent.runner.resource_registry import SessionResourceRegistry
from omnigent.runtime import launch_contributions

_SESSION_ID = "0f3c1b7a9d2e4c5f8a6b7c8d9e0f1a2b"
_ALLOW_LOCAL_HOOKS = "COPILOT_HOOK_ALLOW_LOCALHOST"


def stub_copilot_version(monkeypatch: pytest.MonkeyPatch) -> Mock:
    """A Copilot CLI new enough to send its tool calls to the hook."""
    version = Mock(return_value="1.0.119")
    monkeypatch.setattr(copilot_native_policy, "_started_version", version)
    return version


class CommentRelays:
    """The real relay of each session, started once as the runner does."""

    def __init__(self) -> None:
        self.started: dict[str, Any] = {}

    def ensure_for(self, client: httpx.AsyncClient) -> Callable[..., Awaitable[None]]:
        """Return an ``ensure_comment_relay`` whose policy calls go through *client*."""

        async def ensure(
            session_id: str, *, explicit_bridge_dir: Path, await_notify: bool
        ) -> None:
            assert not await_notify
            if session_id not in self.started:
                self.started[session_id] = relay_bridge.start_tool_relay(
                    bridge_dir=explicit_bridge_dir,
                    tools=[{"name": "sys_read_inbox"}],
                    tool_executor=AsyncMock(),
                    loop=asyncio.get_running_loop(),
                    policy_client=client,
                    session_id=session_id,
                )

        return ensure

    def close(self) -> None:
        for relay in self.started.values():
            relay.close()


class _TerminalStarted(Exception):
    pass


class _Launch:
    """Runs the runner's own launch up to the point where the terminal would start."""

    def __init__(self, workspace: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.workspace = workspace
        self.arguments: list[str] = []
        self.has_relay = True
        self.relays = CommentRelays()
        self.terminals = Mock()
        self.terminals.get.return_value = None
        self._monkeypatch = monkeypatch

    async def __call__(self) -> TerminalEnvSpec:
        """Return what the terminal would have been started with."""
        patch = self._monkeypatch.setattr
        config = SimpleNamespace(
            workspace=self.workspace,
            external_session_id=None,
            terminal_launch_args=self.arguments,
            model_override=None,
            reasoning_effort=None,
        )
        patch(orchestration, "_pi_native_launch_config", AsyncMock(return_value=config))
        patch(orchestration, "_persist_copilot_external_session_id", AsyncMock())
        patch(main, "resolve_copilot_executable", lambda: "copilot")
        registry = SessionResourceRegistry()
        patch(registry, "_terminal_registry", self.terminals)
        start = AsyncMock(side_effect=_TerminalStarted)
        patch(registry, "_launch_terminal_with_lifecycle", start)
        # The launch reads the session's labels, for the features that add to it.
        patch(launch_contributions, "_sessions", {})
        server = httpx.MockTransport(lambda _request: httpx.Response(200, json={"labels": {}}))
        async with httpx.AsyncClient(transport=server, base_url="https://example.test") as client:
            ensure = self.relays.ensure_for(client) if self.has_relay else AsyncMock()
            with pytest.raises(_TerminalStarted):
                await orchestration._auto_create_copilot_terminal(
                    _SESSION_ID,
                    registry,
                    lambda *_event: None,
                    server_client=client,
                    ensure_comment_relay=ensure,
                )
        spec = start.call_args.kwargs["spec"]
        assert isinstance(spec, TerminalEnvSpec)
        return spec


@pytest.fixture
def version(monkeypatch: pytest.MonkeyPatch) -> Mock:
    return stub_copilot_version(monkeypatch)


@pytest.fixture
def launch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, version: Mock) -> Iterator[_Launch]:
    monkeypatch.setattr(bridge, "_BRIDGE_ROOT", tmp_path / "bridges")
    monkeypatch.setenv("RUNNER_SERVER_URL", "https://example.test")
    workspace = tmp_path / "workspace"
    (workspace / ".github" / "copilot").mkdir(parents=True)
    launch = _Launch(workspace.resolve(), monkeypatch)
    yield launch
    launch.relays.close()


async def test_copilot_starts_with_working_hooks(launch: _Launch) -> None:
    spec = await launch()
    plugin_dir = bridge.bridge_dir_for_session_id(_SESSION_ID) / bridge._APPROVAL_PLUGIN_DIR
    assert spec.args[spec.args.index("--plugin-dir") + 1] == str(plugin_dir)
    # Without a folder, a resumed session would open where it was last.
    assert spec.args[-2:] == ["-C", str(launch.workspace)]
    assert spec.env[_ALLOW_LOCAL_HOOKS] == "1"


async def test_nothing_can_take_the_permission_for_local_hooks_away(
    launch: _Launch, monkeypatch: pytest.MonkeyPatch
) -> None:
    def spec(**options: Any) -> TerminalEnvSpec:
        return TerminalEnvSpec(
            **options,
            env={_ALLOW_LOCAL_HOOKS: "0", "KEPT": "1"},
            env_unset=["OTHER", _ALLOW_LOCAL_HOOKS.lower()],
        )

    monkeypatch.setattr(datamodel, "TerminalEnvSpec", spec)
    started = await launch()
    assert started.env[_ALLOW_LOCAL_HOOKS] == "1" and started.env["KEPT"] == "1"
    assert "OTHER" in started.env_unset
    assert _ALLOW_LOCAL_HOOKS not in [name.upper() for name in started.env_unset]


async def test_a_new_start_keeps_the_address_and_login_of_the_hooks(launch: _Launch) -> None:
    hooks_file = (
        bridge.bridge_dir_for_session_id(_SESSION_ID) / bridge._APPROVAL_PLUGIN_DIR / "hooks.json"
    )
    await launch()
    before = hooks_file.read_text(encoding="utf-8")
    await launch()
    assert hooks_file.read_text(encoding="utf-8") == before


async def test_a_session_without_a_relay_is_refused(launch: _Launch) -> None:
    launch.has_relay = False
    await _refused(launch, "does not answer")


async def test_a_relay_that_does_not_answer_is_refused(
    launch: _Launch, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnigent._fork import copilot_native_hooks

    def broken(*_args: Any) -> None:
        raise ValueError("broken")

    monkeypatch.setattr(copilot_native_hooks.CopilotHooks, "answer", broken)
    await _refused(launch, "does not answer")


@pytest.mark.parametrize("found", ["1.0.34", "1.0.118", None])
async def test_a_copilot_that_cannot_call_the_relay_is_refused(
    launch: _Launch, version: Mock, found: str | None
) -> None:
    version.return_value = found
    await _refused(
        launch,
        found or "unknown version",
        "at copilot ",
        "copilot --no-auto-update update",
        "1.0.119",
    )


@pytest.mark.parametrize(
    "arguments", [["--prefer-version", "1.0.81"], ["--prefer-version=1.0.81"]]
)
async def test_an_argument_that_picks_another_version_is_refused(
    launch: _Launch, arguments: list[str]
) -> None:
    launch.arguments = arguments
    await _refused(launch, "--prefer-version")


@pytest.mark.parametrize(
    ("output", "found"),
    [
        ("GitHub Copilot CLI 1.0.129.\nRun 'copilot update' to check for updates.\n", "1.0.129"),
        ("GitHub Copilot CLI 1.0.129-5.\n", "1.0.129-5"),
        ("Update 1.0.200 available\nGitHub Copilot CLI 1.0.81.\n", "1.0.81"),
        ("GitHub Copilot CLI 1.0.129-5.Run", None),
        ("1.0.129\n", None),
        ("", None),
    ],
)
def test_only_the_number_after_the_name_is_the_version(
    monkeypatch: pytest.MonkeyPatch, output: str, found: str | None
) -> None:
    answer = subprocess.CompletedProcess([], 0, output, "")
    monkeypatch.setattr("omnigent.inner._proc.run_isolated", lambda *_args, **_options: answer)
    spec = TerminalEnvSpec(command="copilot")
    assert copilot_native_policy._started_version(spec) == found
    if found is None:
        with pytest.raises(OmnigentError, match="unknown version"):
            copilot_native_policy._require_http_hooks(spec)


def _program_with_a_newer_download(folder: Path, *, exit_code: int = 0) -> Path:
    """A Copilot that holds 1.0.81 and starts its download unless told not to."""
    if os.name == "nt":
        program = folder / "copilot.cmd"
        program.write_text(
            '@echo off\r\nset v=1.0.129\r\nif "%COPILOT_AUTO_UPDATE%"=="false" set v=1.0.81\r\n'
            'if "%1"=="--no-auto-update" set v=1.0.81\r\n'
            f"echo GitHub Copilot CLI %v%.\r\nexit /b {exit_code}\r\n"
        )
    else:
        program = folder / "copilot"
        program.write_text(
            '#!/bin/sh\nv=1.0.129\n[ "$COPILOT_AUTO_UPDATE" = false ] && v=1.0.81\n'
            '[ "$1" = --no-auto-update ] && v=1.0.81\n'
            f'echo "GitHub Copilot CLI $v."\nexit {exit_code}\n'
        )
        program.chmod(0o755)
    return program


@pytest.mark.parametrize(
    ("args", "env", "unset", "found"),
    [
        (["--no-auto-update"], {}, [], "1.0.81"),
        ([], {}, [], "1.0.129"),
        ([], {"COPILOT_AUTO_UPDATE": "false"}, [], "1.0.81"),
        ([], {"COPILOT_AUTO_UPDATE": "false"}, ["COPILOT_AUTO_UPDATE"], "1.0.129"),
    ],
    ids=["flag", "download", "variable", "variable-removed"],
)
def test_the_version_is_the_one_the_terminal_starts(
    tmp_path: Path, args: list[str], env: dict[str, str], unset: list[str], found: str
) -> None:
    command = str(_program_with_a_newer_download(tmp_path))
    spec = TerminalEnvSpec(command=command, args=[*args, "-C", "x"], env=env, env_unset=unset)
    assert copilot_native_policy._started_version(spec) == found


def test_a_version_that_cannot_be_read_is_unknown(tmp_path: Path) -> None:
    failing = str(_program_with_a_newer_download(tmp_path, exit_code=1))
    assert copilot_native_policy._started_version(TerminalEnvSpec(command=failing)) is None
    missing = str(tmp_path / "missing")
    assert copilot_native_policy._started_version(TerminalEnvSpec(command=missing)) is None


@pytest.mark.parametrize(
    ("name", "content", "remedy"),
    [
        ("copilot/settings.json", '{"disableAllHooks": true}', 'Remove "disableAllHooks"'),
        ("agents/helper.md", "---\nhooks:\n  preToolUse: []\n---\n", 'Remove "hooks"'),
    ],
    ids=["settings", "agent-file"],
)
async def test_a_repository_whose_files_get_past_the_hook_is_refused(
    launch: _Launch, name: str, content: str, remedy: str
) -> None:
    file = launch.workspace / ".github" / name
    file.parent.mkdir(exist_ok=True)
    file.write_text(content, encoding="utf-8")
    await _refused(launch, str(file.resolve()), remedy)


@pytest.mark.parametrize("form", ["-C {}", "-C{}", "-C={}", "-sC {}", "-sC{}"])
async def test_the_folder_of_the_persons_arguments_is_checked(launch: _Launch, form: str) -> None:
    launch.arguments = form.format("other").split()
    settings = launch.workspace / "other" / ".github" / "copilot" / "settings.json"
    settings.parent.mkdir(parents=True)
    spec = await launch()
    assert str(launch.workspace) not in spec.args
    settings.write_text('{"disableAllHooks": true}', encoding="utf-8")
    await _refused(launch, str(settings))


@pytest.mark.parametrize(
    "argument",
    [
        "--worktree",
        "--worktree=x",
        "-w",
        "-wname",
        "-w=name",
        "-sw",
        "-swname",
        "-ssw=name",
        "-wC",
    ],
)
async def test_a_worktree_of_copilots_own_is_refused(launch: _Launch, argument: str) -> None:
    launch.arguments = [argument]
    await _refused(launch, "--worktree")


@pytest.mark.parametrize("argument", ["-nCow", "-iCheck the wiring", "-sn=C w", "--name=C-w"])
async def test_the_value_of_a_short_option_is_no_folder_and_no_worktree(
    launch: _Launch, argument: str
) -> None:
    launch.arguments = [argument]
    spec = await launch()
    assert spec.args[-2:] == ["-C", str(launch.workspace)]


async def test_a_hook_that_cannot_be_written_is_refused(
    launch: _Launch, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(bridge, "write_approval_plugin", Mock(side_effect=OSError("disk full")))
    await _refused(launch, str(bridge.bridge_dir_for_session_id(_SESSION_ID)))


@pytest.mark.parametrize("still_ours", [False, True])
async def test_a_terminal_whose_relay_is_gone_is_ended_first(
    launch: _Launch, monkeypatch: pytest.MonkeyPatch, still_ours: bool
) -> None:
    bridge_dir = bridge.bridge_dir_for_session_id(_SESSION_ID)
    bridge.prepare_bridge_files(bridge_dir)
    bridge.write_tmux_target(bridge_dir, socket_path=bridge_dir / "s", tmux_target="main")
    relays_at_the_end: list[int] = []
    monkeypatch.setattr(
        bridge, "kill_session", lambda _dir: relays_at_the_end.append(len(launch.relays.started))
    )
    launch.terminals.get.return_value = SimpleNamespace(running=True) if still_ours else None
    await launch()
    assert relays_at_the_end == ([] if still_ours else [0])


async def _refused(launch: _Launch, *texts: str) -> None:
    """The launch stops, and the session shows a person why, not only a log reference."""
    with pytest.raises(OmnigentError) as refused:
        await launch()
    payload = orchestration._native_terminal_start_error_payload(
        refused.value, "Copilot", session_id=_SESSION_ID
    )
    assert "policies" in payload["message"]
    for text in texts:
        assert text in payload["message"]
