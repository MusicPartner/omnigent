"""Native Copilot's terminal starts only when its tool calls go to the policies."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from omnigent._fork import copilot_native_hook_watch, copilot_native_policy
from omnigent._fork.copilot_native_approvals import hooks_of
from omnigent._fork.copilot_native_open_calls import no_question_can_come
from omnigent.errors import OmnigentError
from omnigent.harnesses.claude_native import bridge as relay_bridge
from omnigent.harnesses.copilot_native import bridge, main
from omnigent.inner import datamodel
from omnigent.inner.datamodel import TerminalEnvSpec
from omnigent.onboarding import harness_install
from omnigent.runner.native import orchestration
from omnigent.runner.resource_registry import SessionResourceRegistry
from omnigent.runtime import launch_contributions

_SESSION_ID = "0f3c1b7a9d2e4c5f8a6b7c8d9e0f1a2b"
_ALLOW_LOCAL_HOOKS = "COPILOT_HOOK_ALLOW_LOCALHOST"


def stub_copilot_version(monkeypatch: pytest.MonkeyPatch) -> Mock:
    """A GitHub Copilot new enough to send its tool calls to the hook."""
    version = Mock(return_value="1.0.119")
    monkeypatch.setattr(copilot_native_policy, "_reported_version", version)
    monkeypatch.setattr(harness_install, "harness_cli_binary", lambda _key: "copilot")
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
        self.events: list[dict[str, Any]] = []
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
                    lambda _session_id, event: self.events.append(event),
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
    # A message sent during a turn needs Copilot's list of queued messages, and known calls.
    assert spec.env["COPILOT_CLI_ENABLED_FEATURE_FLAGS"].endswith("QUEUE_MANAGER")
    assert no_question_can_come(bridge.bridge_dir_for_session_id(_SESSION_ID), 0.0)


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


@pytest.mark.parametrize("proxy", ["HTTP_PROXY", "ALL_PROXY", None])
async def test_a_proxy_does_not_take_the_calls_to_the_relay(
    launch: _Launch, monkeypatch: pytest.MonkeyPatch, proxy: str | None
) -> None:
    """The terminal inherits the proxy of the host; ACP starts the same program this way."""
    for name in ("HTTP_PROXY", "ALL_PROXY", "NO_PROXY", "http_proxy", "all_proxy", "no_proxy"):
        monkeypatch.delenv(name, raising=False)
    if proxy is not None:
        monkeypatch.setenv(proxy, "http://proxy.example.com:3128")
        monkeypatch.setenv("NO_PROXY", "a.example")
    spec = await launch()
    direct = "a.example,127.0.0.1" if proxy else None
    assert (spec.env.get("NO_PROXY"), spec.env.get("no_proxy")) == (direct, direct)


@pytest.mark.parametrize("inherit", [True, False])
async def test_a_person_can_keep_the_repositorys_servers_out(
    launch: _Launch, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, inherit: bool
) -> None:
    """The terminal trusts the folder and reads its files, unlike the SDK and ACP."""
    settings = tmp_path / "omnigent-settings"
    settings.mkdir()
    rule = {"inherit": inherit, "allow": ["mail"]}
    (settings / "config.yaml").write_text(json.dumps({"mcp": rule}), encoding="utf-8")
    monkeypatch.setenv("OMNIGENT_CONFIG_HOME", str(settings))
    monkeypatch.setattr("omnigent._fork.copilot_assets.servers_left_out", lambda *_, **__: [])
    servers = {name: {"command": "x"} for name in ("wiki", "mail", "Omnigent")}
    (launch.workspace / ".mcp.json").write_text(json.dumps({"mcpServers": servers}), "utf-8")
    args = (await launch()).args
    assert args[args.index("-C") + 2 :] == ([] if inherit else ["--disable-mcp-server", "wiki"])


async def test_a_new_start_keeps_the_address_and_login_of_the_hooks(launch: _Launch) -> None:
    hooks_file = (
        bridge.bridge_dir_for_session_id(_SESSION_ID) / bridge._APPROVAL_PLUGIN_DIR / "hooks.json"
    )
    await launch()
    before = hooks_file.read_text(encoding="utf-8")
    await launch()
    assert hooks_file.read_text(encoding="utf-8") == before


async def test_each_new_terminal_has_to_show_its_hooks_again(launch: _Launch) -> None:
    """The organization's setting can change between two starts of Copilot."""
    await launch()
    session = hooks_of(bridge.bridge_dir_for_session_id(_SESSION_ID))
    assert session is not None
    session.ran = True
    await launch()
    assert not session.ran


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


@pytest.mark.parametrize(
    ("found", "problem"),
    [
        ("1.0.34", "1.0.34 is too old"),
        ("1.0.118", "1.0.118 is too old"),
        (None, "did not report its version"),
    ],
    ids=["1.0.34", "1.0.118", "None"],
)
async def test_a_copilot_that_cannot_call_the_relay_is_refused(
    launch: _Launch, version: Mock, found: str | None, problem: str
) -> None:
    version.return_value = found
    await _refused(
        launch,
        "copilot update",
        "1.0.119 or newer",
        problem=problem,
    )


@pytest.mark.parametrize(
    "arguments",
    [["--prefer-version", "1.0.81"], ["--prefer-version=1.0.81"], ["--no-auto-update"]],
)
async def test_an_argument_that_picks_another_version_is_refused(
    launch: _Launch, arguments: list[str]
) -> None:
    launch.arguments = arguments
    await _refused(launch, arguments[0].partition("=")[0])


@pytest.mark.parametrize("arguments", [["--deny-tool", "shell"], ["--deny-tool=shell(git push)"]])
async def test_a_denial_that_a_yes_on_a_card_would_beat_is_refused(
    launch: _Launch, arguments: list[str]
) -> None:
    launch.arguments = ["--no-color", *arguments]
    remedies = ("Deny the tool in Omnigent's policies", f"--resume {_SESSION_ID} --no-color")
    await _refused(launch, "--deny-tool", *remedies)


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


async def test_a_terminal_that_lost_the_hook_is_closed_and_starts_again_without_the_file(
    launch: _Launch,
) -> None:
    bridge_dir = bridge.bridge_dir_for_session_id(_SESSION_ID)
    await launch()
    terminal = copilot_native_hook_watch._terminals[bridge_dir]
    assert not terminal.running()
    launch.terminals.get.return_value = SimpleNamespace(running=True)
    assert terminal.running()
    entry = SimpleNamespace(terminal_name="copilot", session_key="main", instance=Mock())
    launch.terminals.list_for_conversation.return_value = [entry]
    launch.terminals.close = AsyncMock(return_value=True)
    await terminal.end()
    launch.terminals.close.assert_awaited_once_with(_SESSION_ID, "copilot", "main")
    assert [event["type"] for event in launch.events] == [
        "session.resource.deleted",
        "session.status",
    ]
    # What the next message meets: a refused start, and once the file is gone a working one.
    launch.terminals.get.return_value = None
    file = launch.workspace / ".github" / "copilot" / "settings.json"
    file.write_text('{"disableAllHooks": true}', encoding="utf-8")
    await _refused(launch, "then send your message again")
    with pytest.raises(RuntimeError, match=r"not sent: .*disableAllHooks"):
        assert not bridge.wait_for_ready(bridge_dir)  # at once: no terminal comes
        bridge.inject_user_message(bridge_dir, content="go on")
    file.unlink()
    await launch()
    assert copilot_native_hook_watch.refusal(bridge_dir) is None


@pytest.mark.parametrize("form", ["-C {}", "-C{}", "-C={}", "-sC {}", "-sC{}"])
async def test_the_folder_of_the_persons_arguments_is_checked(launch: _Launch, form: str) -> None:
    launch.arguments = form.format("other").split()
    settings = launch.workspace / "other" / ".github" / "copilot" / "settings.json"
    settings.parent.mkdir(parents=True)
    spec = await launch()
    assert str(launch.workspace) not in spec.args
    # What comes later is watched in the same folder.
    watch = copilot_native_hook_watch._watches[bridge.bridge_dir_for_session_id(_SESSION_ID)]
    assert settings.resolve() in watch.files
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


async def _refused(launch: _Launch, *texts: str, problem: str = "policies") -> None:
    """The launch stops, and the session shows a person why, not only a log reference."""
    with pytest.raises(OmnigentError) as refused:
        await launch()
    payload = orchestration._native_terminal_start_error_payload(
        refused.value, "Copilot", session_id=_SESSION_ID
    )
    assert problem in payload["message"].lower()
    for text in texts:
        assert text in payload["message"]
