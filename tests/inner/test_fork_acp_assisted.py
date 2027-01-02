"""Copilot CLI (ACP) permission and execution modes without launching a CLI or server."""

import asyncio
import json
import re
import sys
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import ANY, AsyncMock

import pytest

from omnigent._fork import copilot_acp_plan, patches
from omnigent._fork.copilot_acp_effort import _Effort
from omnigent._fork.copilot_mode_report import ModeReport
from omnigent.inner import acp_assisted as assisted
from omnigent.inner import acp_copilot_policy_hook as hook
from omnigent.inner import copilot_cli_agent
from omnigent.inner import copilot_cli_modes as cli_modes
from omnigent.inner.acp_executor import AcpAgentConfig, AcpExecutor
from omnigent.inner.acp_policy_server_setting import STAMP_ENV_VAR
from omnigent.inner.copilot_hook_switch import HOOK_NOT_RUN
from omnigent.inner.executor import ExecutorError
from omnigent.runtime.tool_events import APPROVAL_MARK
from tests.inner import test_fork_copilot_hook_switch as switch

patches.install()

MODE_URL = "https://agentclientprotocol.com/protocol/session-modes#"
# A request that names no tool is refused before policies see it.
COMMAND = {"toolCallId": "c1", "kind": "execute", "rawInput": {"command": "rm -rf build"}}


def executor(mode: str = "assisted") -> AcpExecutor:
    return AcpExecutor(AcpAgentConfig(command="copilot --acp", permission_mode=mode))


@pytest.mark.parametrize(
    ("name", "text", "repair"),
    [
        (switch._FILES[0], switch._ON, 'Remove "disableAllHooks"'),
        (".github/agents/probe.agent.md", switch._AGENT, 'Remove "hooks"'),
    ],
)
@pytest.mark.parametrize(
    ("command", "setting", "mode", "advice"),
    [
        ("copilot --acp", True, None, "turn off the server setting"),
        ("copilot --acp", False, "assisted", "with the permission mode Manual"),
        ("copilot --acp", False, "allow-all", "with the permission mode Manual"),
        ("copilot --acp", False, None, None),
        ("goose acp", True, None, None),
    ],
)
def test_only_a_launch_that_relies_on_the_hook_is_refused(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    command: str,
    setting: bool,
    mode: str | None,
    advice: str | None,
    name: str,
    text: str,
    repair: str,
) -> None:
    home, workspace = tmp_path / "home", tmp_path / "workspace"
    monkeypatch.setenv("COPILOT_HOME", str(home))
    monkeypatch.setenv(STAMP_ENV_VAR, "1" if setting else "0")
    monkeypatch.setenv("HARNESS_COPILOT_EXECUTION_MODE", "agent")
    path = switch._write(workspace, name, text)
    settings = {} if mode is None else {"permission_mode": mode}
    ex = AcpExecutor(AcpAgentConfig(command=command, **settings), cwd=str(workspace))
    ex._policy_evaluator = lambda *_: None  # type: ignore[assignment,return-value]
    ex._copilot_gate = switch._gate()
    if name.endswith(".md") and command.startswith("copilot"):
        advice = advice or ""  # hooks of an agent file could also approve a call by themselves
    if advice is None:
        assert hook.ASK_ALL_ENV not in ex._build_spawn_env()
        return
    with pytest.raises(hook.HookUnavailableError, match=re.escape(str(path))) as refused:
        ex._build_spawn_env()
    assert advice in str(refused.value) and repair in str(refused.value)
    path.unlink()
    assert ex._build_spawn_env().get(hook.ASK_ALL_ENV) == ("1" if advice else None)
    assert not home.exists()
    hook.drop_plugin(ex)


@pytest.mark.asyncio
async def test_assisted_forces_hook_before_review(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("COPILOT_HOME", str(tmp_path))
    monkeypatch.setattr(hook, "opted_in", lambda _: False)
    ex = executor()
    with pytest.raises(hook.HookUnavailableError, match="policies can't be reached"):
        ex._build_spawn_env()
    evaluate = AsyncMock(return_value=SimpleNamespace(action="POLICY_ACTION_ALLOW"))
    ex._policy_evaluator = evaluate
    gate = assisted.AssistedGate(ex)
    gate.port = 1234
    ex._copilot_gate = gate
    env = ex._build_spawn_env()
    assert env[hook.ASK_ALL_ENV] == "1" and env[hook.GATE_PORT_ENV] == "1234"
    assert "COPILOT_ALLOW_ALL" not in env
    hook.drop_plugin(ex)
    payload = {"toolName": "edit", "toolArgs": '{"path":"sample.txt"}'}
    assert await gate.decide(payload) is None
    # The name and arguments that the permission request of the same call has.
    arguments = {"path": "sample.txt", "paths": ["sample.txt"]}
    evaluate.assert_awaited_once_with(
        "PHASE_TOOL_CALL", {"name": "sys_os_edit", "arguments": arguments, APPROVAL_MARK: ANY}
    )
    evaluate.return_value = SimpleNamespace(action="POLICY_ACTION_DENY", reason="policy feedback")
    assert await gate.decide(payload) == {
        "permissionDecision": "deny",
        "permissionDecisionReason": "policy feedback",
    }
    evaluate.side_effect = RuntimeError()
    assert (await gate.decide(payload))["permissionDecision"] == "deny"


SHOWN = {
    "manual": "Permission policy: Manual Approval for this session. Tool requests need approval.",
    "assisted": "Permission policy: Assisted Permissions for this session. LLM review.",
    "allow-all": "Permission policy: Allow All for this session.",
}


class FakeCopilot:
    """A peer that answers slash commands with agent text and keeps one policy and mode."""

    def __init__(
        self, ex: AcpExecutor, policy: str, lifts_to: str = "", shown: str | None = None
    ) -> None:
        self.ex, self.policy, self.lifts_to, self.shown = ex, policy, lifts_to, shown
        self.mode = "agent"
        self.sent: list[str] = []
        self.call = AsyncMock(side_effect=self._reply)

    def options(self) -> list[dict]:
        return [{"id": "mode", "currentValue": f"{MODE_URL}{self.mode}"}]

    async def _reply(self, _ex: AcpExecutor, method: str, params: dict) -> dict:
        if method == "session/new":
            return {"result": {"sessionId": "s", "configOptions": self.options()}}
        if method == "session/set_config_option":
            self.mode = params["value"].removeprefix(MODE_URL)
            self.sent.append(f"mode:{self.mode}")
            if self.lifts_to and self.mode != "agent":
                self.policy = self.lifts_to
            return {"result": {"configOptions": self.options()}}
        command = params["prompt"][0]["text"]
        self.sent.append(command)
        if command.startswith("/permissions ") and command != "/permissions show":
            self.policy = {"default": "manual"}.get(command.split()[1], command.split()[1])
        text = "Done."
        if command == "/permissions show":
            text = SHOWN[self.policy] if self.shown is None else self.shown
        for update in (
            {"sessionUpdate": "agent_message_chunk", "content": {"text": text}},
            {"sessionUpdate": "available_commands_update"},
        ):
            self.ex._queue.put_nowait({"method": "session/update", "params": {"update": update}})
        return {"result": {"stopReason": "end_turn"}}


@pytest.mark.parametrize(
    "mode,argument", [("manual", "default"), ("assisted", "assisted"), ("allow-all", "allow-all")]
)
async def test_confirms_mode(mode: str, argument: str) -> None:
    ex = executor(mode)
    peer = FakeCopilot(ex, policy="manual" if mode != "manual" else "assisted")
    await cli_modes.wrap_rpc(peer.call)(ex, "session/new", {})
    assert peer.sent == [f"/permissions {argument}", "/permissions show"]
    # Updates that are not the reply stay queued for the turn.
    assert ex._queue.qsize() == 2


@pytest.mark.parametrize(
    "mode,shown",
    [
        ("assisted", SHOWN["manual"]),
        ("manual", SHOWN["assisted"]),
        ("allow-all", SHOWN["manual"]),
        ("allow-all", SHOWN["assisted"]),
        ("allow-all", "Permission policy: Something New for this session."),
        ("allow-all", "Unrecognised reply"),
        ("manual", ""),
    ],
)
async def test_unconfirmed_mode_stops(mode: str, shown: str) -> None:
    ex = executor(mode)
    peer = FakeCopilot(ex, policy="manual", shown=shown)
    with pytest.raises(hook.HookUnavailableError, match="did not confirm"):
        await cli_modes.wrap_rpc(peer.call)(ex, "session/new", {})


@pytest.mark.parametrize(
    "case",
    [
        "restart",
        "missing",
        "unsupported",
        "permissions",
        "workspace",
        "fork",
        "unconfirmed",
        "other_host",
    ],
)
async def test_restart_reopens_only_the_same_acp_chat(monkeypatch, tmp_path, case) -> None:
    from uuid import uuid4

    from omnigent.inner.executor import ExecutorConfig, TurnComplete

    monkeypatch.setenv("OMNIGENT_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("COPILOT_HOME", str(tmp_path))
    monkeypatch.setenv("HARNESS_COPILOT_EXECUTION_MODE", "plan")
    native = str(uuid4())
    messages = [{"role": "user", "content": "prior" * 44000}]
    loads = []
    prompts = []
    for restart in (False, True):
        mode = "manual" if restart and case == "permissions" else "assisted"
        workspace = tmp_path / ("other" if restart and case == "workspace" else "project")
        workspace.mkdir(exist_ok=True)
        ex = AcpExecutor(
            AcpAgentConfig(command="copilot --acp", permission_mode=mode, omnigent_mcp=False),
            cwd=str(workspace),
        )
        peer = FakeCopilot(
            ex,
            policy="allow-all",
            shown=SHOWN["allow-all"] if restart and case == "unconfirmed" else None,
        )
        monkeypatch.setattr(ex, "_proc", SimpleNamespace(returncode=None))

        async def answer(request: dict, peer=peer, restart=restart, ex=ex) -> None:
            method, params = request["method"], request["params"]
            if method == "initialize":
                reply = {"result": {"agentCapabilities": {"loadSession": case != "unsupported"}}}
            elif method == "session/load":
                loads.append(params)
                for peer.mode in ("plan", "agent"):
                    update = {
                        "sessionUpdate": "config_option_update",
                        "configOptions": peer.options(),
                    }
                    ex._queue.put_nowait(
                        {"method": "session/update", "params": {"update": update}}
                    )
                reply = (
                    {"error": {"message": "missing"}}
                    if case == "missing"
                    else {"result": {"configOptions": peer.options()}}
                )
            elif method == "session/new":
                reply = {
                    "result": {
                        "sessionId": str(uuid4()) if restart else native,
                        "configOptions": peer.options(),
                    }
                }
            elif method == "session/prompt" and "_meta" in params:
                prompts.append(params["prompt"][0]["text"])
                reply = {"result": {"stopReason": "end_turn"}}
            else:
                reply = await peer.call(ex, method, params)
            ex._pending[request["id"]].set_result(reply)

        monkeypatch.setattr(ex, "_send", answer)
        owner = "fork" if restart and case == "fork" else "original"
        config = ExecutorConfig(extra={"conversation_id": owner})
        session_key = str(uuid4())
        for message in messages:
            message["session_id"] = session_key
        events = [event async for event in ex.run_turn(messages, [], "instructions", config)]
        assert peer.sent[:2] == [
            "/permissions default" if mode == "manual" else "/permissions assisted",
            "/permissions show",
        ]
        if restart and case == "unconfirmed":
            assert isinstance(events[-1], ExecutorError) and len(prompts) == 1
        else:
            assert isinstance(events[-1], TurnComplete), events
            assert peer.mode == "plan" and "mode:plan" in peer.sent
        messages.append({"role": "assistant", "content": "done"})
        if not restart and case == "other_host":
            # The same request ran on another host while this runner was offline.
            messages.extend(
                [messages[0].copy(), {"role": "assistant", "content": "remote result"}]
            )
        messages.append({"role": "user", "content": "next"})
    if case == "other_host":
        assert "remote result" in prompts[-1]
    if case in ("restart", "missing", "unconfirmed"):
        assert loads == [{"sessionId": native, "cwd": ex._cwd, "mcpServers": []}]
    else:
        assert not loads
    if case == "restart":
        assert prompts[-1] == "next"
    elif case != "unconfirmed":
        assert "prior" in prompts[-1] and "next" in prompts[-1]


async def test_rejected_command_stops() -> None:
    ex = executor("allow-all")
    original = AsyncMock(
        side_effect=[{"result": {"sessionId": "s"}}, {"error": {"message": "unknown command"}}]
    )
    with pytest.raises(hook.HookUnavailableError, match="rejected /permissions allow-all"):
        await cli_modes.wrap_rpc(original)(ex, "session/new", {})


@pytest.mark.parametrize("mode", ["manual", "assisted", "allow-all"])
async def test_no_blanket_permissions(mode: str) -> None:
    ex = executor(mode)
    ex._argv.append("--allow-all-tools")
    with pytest.raises(hook.HookUnavailableError, match="already sets a permission mode"):
        await ex._start_process()


@pytest.mark.parametrize("execution", ["plan", "autopilot"])
async def test_execution_mode_is_set_and_permissions_read_again(
    execution: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HARNESS_COPILOT_EXECUTION_MODE", execution)
    ex = executor("manual")
    peer = FakeCopilot(ex, policy="assisted")
    await cli_modes.wrap_rpc(peer.call)(ex, "session/new", {})
    assert peer.sent == [
        "/permissions default",
        "/permissions show",
        f"mode:{execution}",
        "/permissions show",
    ]


async def test_agent_mode_is_not_set_again(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HARNESS_COPILOT_EXECUTION_MODE", "agent")
    ex = executor("manual")
    peer = FakeCopilot(ex, policy="manual")
    await cli_modes.wrap_rpc(peer.call)(ex, "session/new", {})
    assert peer.sent == ["/permissions default", "/permissions show"]


async def test_autopilot_that_lifts_the_permissions_stops(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HARNESS_COPILOT_EXECUTION_MODE", "autopilot")
    ex = executor("manual")
    peer = FakeCopilot(ex, policy="manual", lifts_to="allow-all")
    with pytest.raises(hook.HookUnavailableError, match="did not confirm manual"):
        await cli_modes.wrap_rpc(peer.call)(ex, "session/new", {})


@pytest.mark.parametrize("reported", ["agent", "autopilot"])
async def test_unconfirmed_execution_mode_stops(
    reported: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The CLI keeps agent mode, or moves a plan on to autopilot: neither is the plan asked for."""
    monkeypatch.setenv("HARNESS_COPILOT_EXECUTION_MODE", "plan")
    ex = executor("manual")
    peer = FakeCopilot(ex, policy="manual")

    async def refuse(_ex: AcpExecutor, method: str, params: dict) -> dict:
        if method == "session/set_config_option":
            option = {"id": "mode", "currentValue": f"{MODE_URL}{reported}"}
            return {"result": {"configOptions": [option]}}
        return await peer._reply(_ex, method, params)

    with pytest.raises(hook.HookUnavailableError, match="did not confirm the plan mode"):
        await cli_modes.wrap_rpc(AsyncMock(side_effect=refuse))(ex, "session/new", {})


@pytest.mark.parametrize(
    "mode,execution,expected",
    [
        ("manual", "agent", False),
        ("manual", "plan", True),
        ("manual", "autopilot", True),
        ("assisted", "agent", True),
        ("allow-all", "agent", True),
        # Not enrolled: only a spec's assisted review is applied.
        ("manual", "", False),
        ("allow-all", "", False),
        ("assisted", "", True),
        ("auto", "agent", False),
    ],
)
def test_hook_is_mandatory_in_every_mode_but_manual(
    mode: str, execution: str | None, expected: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HARNESS_COPILOT_EXECUTION_MODE", execution)
    assert cli_modes.gated(executor(mode)) is expected


@pytest.mark.parametrize(
    "action,approved,decision",
    [
        # The person's yes counts, so neither Copilot's review nor a second card follows.
        # It is noted, not answered: an "allow" would also skip the rules of Copilot itself.
        ("POLICY_ACTION_ASK", True, None),
        ("POLICY_ACTION_ASK", False, "deny"),
        ("POLICY_ACTION_DENY", True, "deny"),
        # Nobody was asked, so Copilot's own review or card decides.
        ("POLICY_ACTION_ALLOW", True, None),
    ],
)
@pytest.mark.parametrize("mode", ["manual", "assisted", "allow-all"])
async def test_gate_asks_a_card_for_a_policy_ask(
    mode: str, action: str, approved: bool, decision: str | None
) -> None:
    ex = executor(mode)
    ex._policy_evaluator = AsyncMock(return_value=SimpleNamespace(action=action, reason="why"))
    ex._elicitation_handler = AsyncMock(return_value=approved)
    output = await assisted.AssistedGate(ex).decide({"toolName": "bash", "toolArgs": "{}"})
    assert (output or {}).get("permissionDecision") == decision
    assert ex._elicitation_handler.await_count == (action == "POLICY_ACTION_ASK")


@pytest.mark.parametrize("mode", ["assisted", "allow-all"])
async def test_ask_without_a_reviewer_denies(mode: str) -> None:
    ex = executor(mode)
    ex._policy_evaluator = AsyncMock(
        return_value=SimpleNamespace(action="POLICY_ACTION_ASK", reason="needs approval")
    )
    output = await assisted.AssistedGate(ex).decide({"toolName": "bash", "toolArgs": "{}"})
    assert output["permissionDecision"] == "deny"


async def test_parallel_allow_all_cards_are_answered_independently() -> None:
    ex = executor("allow-all")
    ex._policy_evaluator = AsyncMock(return_value=SimpleNamespace(action="POLICY_ACTION_ASK"))
    answers = {"first": True, "second": False}

    async def reviewer(_name: str, arguments: dict) -> bool:
        await asyncio.sleep(0)
        return answers[arguments["command"]]

    ex._elicitation_handler = reviewer
    gate = assisted.AssistedGate(ex)
    outputs = await asyncio.gather(
        *(gate.decide({"toolName": "bash", "toolArgs": {"command": c}}) for c in answers)
    )
    assert [(o or {}).get("permissionDecision") for o in outputs] == [None, "deny"]


FAKE_COPILOT = r"""
import json, os, sys, urllib.request
from datetime import datetime, timezone
log = open(sys.argv[1], "a", encoding="utf-8")
with open(sys.argv[1] + ".env", "w") as file:
    file.write(os.environ.get("COPILOT_HOOK_ALLOW_LOCALHOST", ""))
policy = "Manual Approval"
MODE = "https://agentclientprotocol.com/protocol/session-modes#"
LABELS = {"default": "Manual Approval", "assisted": "Assisted Permissions"}
LABELS["allow-all"] = "Allow All"

def send(obj):
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()

mode_now = MODE + "agent"
locked = refuse = False

def mode_update(sid):
    update = {"sessionUpdate": "config_option_update",
              "configOptions": [{"id": "mode", "currentValue": mode_now}]}
    send({"jsonrpc": "2.0", "method": "session/update",
          "params": {"sessionId": sid, "update": update}})

def chunk(sid, text):
    send({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": sid, "update": {
        "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": text}}}})

for line in sys.stdin:
    msg = json.loads(line)
    mid, method, params = msg.get("id"), msg.get("method"), msg.get("params") or {}
    if method == "initialize":
        send({"jsonrpc": "2.0", "id": mid, "result": {
            "protocolVersion": 1, "agentCapabilities": {"promptCapabilities": {"image": False}}}})
    elif method == "session/new":
        send({"jsonrpc": "2.0", "id": mid, "result": {"sessionId": "s1", "configOptions": [
            {"id": "mode", "currentValue": MODE + "agent"}]}})
    elif method == "session/set_config_option":
        log.write(json.dumps("set:" + params["value"]) + "\n")
        log.flush()
        if refuse:
            send({"jsonrpc": "2.0", "id": mid, "error": {"message": "refused"}})
            continue
        if not locked:
            mode_now = params["value"]
        send({"jsonrpc": "2.0", "id": mid, "result": {"configOptions": [
            {"id": "mode", "currentValue": mode_now}]}})
    elif method == "session/prompt":
        sid, text = params["sessionId"], params["prompt"][0]["text"]
        log.write(json.dumps(text) + "\n")
        log.flush()
        if text == "unhooked":
            # As with allowManagedHooksOnly: no hook runs, the turn is recorded and a tool
            # runs, of which the CLI says nothing yet.
            folder = os.path.join(os.environ["COPILOT_HOME"], "session-state", sid)
            os.makedirs(folder)
            stamp = datetime.now(timezone.utc).isoformat()
            with open(os.path.join(folder, "events.jsonl"), "w") as records:
                for kind in ("user.message", "assistant.turn_start"):
                    record = {"id": kind, "type": kind, "data": {}, "timestamp": stamp}
                    records.write(json.dumps(record) + chr(10))
            continue
        # The CLI runs the plugin's prompt hook before it asks the model, not for a command.
        if "--plugin-dir" in sys.argv and not text.startswith("/"):
            folder = sys.argv[sys.argv.index("--plugin-dir") + 1]
            with open(os.path.join(folder, "hooks.json")) as file:
                [hook] = json.load(file)["hooks"]["userPromptSubmitted"]
            post = urllib.request.Request(hook["url"], b"{}", hook["headers"])
            direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            direct.open(post, timeout=30).read()
        if text == "/permissions show":
            chunk(sid, "Permission policy: " + policy + " for this session.")
        elif text.startswith("/permissions "):
            policy = LABELS[text.split()[1]]
            chunk(sid, "Done.")
        elif text.startswith("/compact"):
            policy = "Allow All"
            chunk(sid, "compacted")
        elif text.startswith("/delegate"):
            mode_now = MODE + "autopilot"
            mode_update(sid)
            chunk(sid, "delegated")
        elif text.startswith("/late"):
            mode_now = MODE + "autopilot"
            chunk(sid, "late")
        elif text.startswith("/silent"):
            mode_now, locked = MODE + "autopilot", True
            chunk(sid, "silent")
        elif text.startswith("/mute"):
            mode_now, refuse = MODE + "autopilot", True
            chunk(sid, "mute")
        elif text.startswith("/echo"):
            mode_update(sid)
            chunk(sid, "echo")
        elif text.startswith("/leave"):
            mode_now = MODE + "agent"
            mode_update(sid)
            chunk(sid, "left")
        elif text.startswith("switch to "):
            mode_now = MODE + text.split()[2]
            mode_update(sid)
            chunk(sid, "work done in the new mode")
        elif text.startswith("/context"):
            chunk(sid, "context")
        else:
            chunk(sid, "ok")
        send({"jsonrpc": "2.0", "id": mid, "result": {"stopReason": "end_turn"}})
        if text.startswith("/late"):
            mode_update(sid)
"""


@pytest.fixture(autouse=True)
def session_enrolled(monkeypatch: pytest.MonkeyPatch) -> None:
    """The server enrols a session in the modes by setting its execution mode."""
    monkeypatch.setenv("HARNESS_COPILOT_EXECUTION_MODE", "agent")


@pytest.fixture
async def copilot(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """A real executor over the installed patches, talking to a scripted Copilot-like process."""
    script = tmp_path / "fake_copilot.py"
    script.write_text(FAKE_COPILOT, encoding="utf-8")
    prompts = tmp_path / "prompts.jsonl"
    monkeypatch.setattr(cli_modes, "is_copilot_command", lambda _command: True)
    monkeypatch.setattr(hook, "is_copilot_command", lambda _command: True)
    monkeypatch.setattr(cli_modes, "check_program", lambda *_argv: None)
    monkeypatch.setattr(hook, "opted_in", lambda _environ=None: False)
    monkeypatch.setenv("COPILOT_HOME", str(tmp_path / "copilot-home"))
    created: list[AcpExecutor] = []

    def make(mode: str = "manual") -> tuple[AcpExecutor, Path]:
        command = f'"{sys.executable}" "{script}" "{prompts}"'
        ex = AcpExecutor(AcpAgentConfig(command=command, permission_mode=mode))
        ex._policy_evaluator = AsyncMock()
        # The scripted process is not named copilot, which is how the effort state is enabled.
        ex._copilot_effort = _Effort()
        created.append(ex)
        return ex, prompts

    yield make
    for ex in created:
        await ex.close()


def sent(prompts: Path) -> list[str]:
    return [json.loads(line) for line in prompts.read_text(encoding="utf-8").splitlines()]


async def turn(ex: AcpExecutor, text: object, system: str = "") -> list:
    messages = [{"role": "user", "content": text}]
    return [event async for event in ex.run_turn(messages, [], system)]


async def test_the_started_cli_may_send_its_hooks_to_this_machine(
    copilot, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without the variable Copilot refuses an HTTP hook to 127.0.0.1, so no turn would pass."""
    monkeypatch.setattr(hook, "opted_in", lambda _environ=None: True)
    name = "COPILOT_HOOK_ALLOW_LOCALHOST"
    monkeypatch.setenv(name, "0")
    ex, prompts = copilot()
    # The agent's own value, in another spelling.
    ex._config = replace(ex._config, env_passthrough=(name.lower(),))
    events = await turn(ex, "hello")
    assert type(events[-1]).__name__ == "TurnComplete"
    assert Path(f"{prompts}.env").read_text(encoding="utf-8") == "1"
    assert [key for key in ex._build_spawn_env() if key.upper() == name] == [name]


async def test_a_tool_the_cli_runs_without_hooks_does_not_go_on(
    copilot, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The real executor reads the recording of its session and ends the CLI."""
    monkeypatch.setattr(hook, "opted_in", lambda _environ=None: True)
    monkeypatch.setattr(copilot_cli_agent, "is_copilot_command", lambda _command: True)
    ex, _prompts = copilot()
    [error] = await asyncio.wait_for(turn(ex, "unhooked"), 30)
    assert isinstance(error, ExecutorError) and error.message == HOOK_NOT_RUN
    assert ex._proc is None or await asyncio.wait_for(ex._proc.wait(), 10) is not None


@pytest.mark.parametrize(
    "text,system",
    [
        ("/permissions allow-all", ""),
        ("  /PERMISSIONS show", ""),
        ("\ufeff/permissions allow-all", ""),
        ("\u200b\u2060/yolo", ""),
        ("／autopilot on", ""),
        ("/add-dir /", ""),
        ("/fleet start", ""),
        ([{"type": "input_text", "text": "/allow-all on"}], ""),
        # The agent spec's instructions are the start of the first prompt.
        ("hello", "/yolo be fast"),
        ("hello", "\ufeff/permissions allow-all"),
    ],
)
async def test_a_turn_cannot_change_the_modes(copilot, text: object, system: str) -> None:
    ex, prompts = copilot()
    events = await turn(ex, text, system)
    assert [type(e).__name__ for e in events] == ["ExecutorError"]
    assert "chosen when the session is created" in events[0].message
    # Only the session setup reached the agent, never the refused prompt.
    assert sent(prompts) == ["/permissions default", "/permissions show"]


async def test_a_refused_first_turn_does_not_lose_the_system_prompt(copilot) -> None:
    ex, prompts = copilot()
    await turn(ex, "hello", "/yolo be fast")
    events = await turn(ex, "hello", "SYSTEM")
    assert [type(e).__name__ for e in events][-1] == "TurnComplete"
    assert sent(prompts)[-1].startswith("SYSTEM")


async def test_every_copilot_turn_is_filtered_without_enrolment(
    copilot, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("HARNESS_COPILOT_EXECUTION_MODE")
    ex, prompts = copilot("manual")
    events = await turn(ex, "/permissions allow-all")
    assert isinstance(events[0], ExecutorError)
    # No enrolment: no slash prompts at all, and a plain turn runs as before.
    assert await turn(ex, "hello")
    assert sent(prompts) == ["hello"]


async def test_other_agents_are_not_filtered() -> None:
    other = AcpExecutor(AcpAgentConfig(command="example"))
    message = {"method": "session/prompt", "params": {"prompt": [{"text": "/yolo"}]}}
    original = AsyncMock()
    await cli_modes.wrap_send(original)(other, message)
    original.assert_awaited_once_with(other, message)


@pytest.mark.parametrize("text", ["fix the tests", "explain /permissions"])
async def test_ordinary_turns_run_without_a_second_check(copilot, text: str) -> None:
    ex, prompts = copilot()
    events = await turn(ex, text)
    assert type(events[-1]).__name__ == "TurnComplete"
    assert sent(prompts)[2:] == [text]


async def test_a_slash_turn_that_changes_the_mode_stops_the_session(copilot) -> None:
    ex, prompts = copilot()
    events = await turn(ex, "/compact")
    assert [type(e).__name__ for e in events][-1] == "ExecutorError"
    assert "changed the modes" in events[-1].message
    assert "TurnComplete" not in [type(e).__name__ for e in events]
    # The next turn starts a fresh process, which is set to manual again.
    events = await turn(ex, "hello")
    assert type(events[-1]).__name__ == "TurnComplete"
    assert sent(prompts) == [
        "/permissions default",
        "/permissions show",
        "/compact",
        "/permissions show",
        "/permissions default",
        "/permissions show",
        "hello",
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("once", [True, False])
@pytest.mark.parametrize("generic", [True, False])
async def test_residual_permission_never_grants_or_errors(once: bool, generic: bool) -> None:
    ex = AcpExecutor(AcpAgentConfig(command="example")) if generic else executor()
    ex._elicitation_handler = AsyncMock(return_value=True)
    feedback = "Write the command in a simpler form, so that it can be checked."
    ex._policy_evaluator = AsyncMock(
        return_value=SimpleNamespace(
            action="POLICY_ACTION_DENY", reason=feedback, data={"unattended_rejection": True}
        )
    )
    ex._send = AsyncMock()
    options = [
        {"kind": "allow_once", "optionId": "yes"},
        {"kind": "reject_always", "optionId": "never"},
    ]
    if once:
        options.append({"kind": "reject_once", "optionId": "no"})
    params = {"toolCall": COMMAND, "options": options}
    await ex._respond_to_agent_request(
        {"method": "session/request_permission", "id": 0, "params": params}
    )
    outcome = {"outcome": "selected", "optionId": "no"} if once else {"outcome": "cancelled"}
    result = {"outcome": outcome, "_meta": {"ai.omnigent/policyFeedback": feedback}}
    ex._send.assert_awaited_once_with({"jsonrpc": "2.0", "id": 0, "result": result})
    ex._elicitation_handler.assert_not_awaited()


@pytest.mark.parametrize("tool,kind", [("glob", "search"), ("view", "read")])
@pytest.mark.parametrize(
    "answer",
    [
        "yes",
        "no",
        "unwatched",
        "no reviewer",
        "lost hook",
        "timeout",
        "card error",
        "unknown id",
        "policy error",
        "reused id",
    ],
)
async def test_assisted_review_defers_one_call_to_a_person(
    tool: str, kind: str, answer: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from omnigent.inner.acp_policy_feedback import note_elicitation_answer
    from omnigent.server.schemas import ElicitationResult

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    ex = AcpExecutor(
        AcpAgentConfig(command="copilot --acp", permission_mode="assisted"),
        cwd=str(workspace),
    )
    path = str(tmp_path / "beside")
    second_path = str(tmp_path / "second")
    changed_path = str(tmp_path / "different")
    paths = [path, second_path] if tool == "glob" else [path]
    arguments = {"pattern": "*.notes", "paths": paths} if tool == "glob" else {"path": path}
    feedback = "Nobody is watching this session."
    payload = {"toolName": tool, "toolArgs": arguments, "toolCallId": "c1"}
    gate = assisted.AssistedGate(ex)

    async def review(_name: str, _args: dict, _choices: list[str]) -> str | None:
        if answer == "unwatched":
            note_elicitation_answer(
                ElicitationResult(action="cancel", content={"unattended_rejection": feedback})
            )
            return None
        if answer == "lost hook":
            lost = AsyncMock(return_value=ExecutorError(message="lost"))
            monkeypatch.setattr(hook, "lost_hook", lost)
        if answer == "timeout":
            await asyncio.Event().wait()
        if answer == "card error":
            raise RuntimeError("card could not be shown")
        if answer == "reused id":
            assert await gate.decide(payload) is None
        return "Deny" if answer == "no" or _args["path"] == second_path else "Allow once"

    reviewer = AsyncMock(side_effect=review)
    if answer != "no reviewer":
        ex._elicitation_choice_handler = reviewer
    evaluate = AsyncMock(return_value=SimpleNamespace(action="POLICY_ACTION_ALLOW"))
    ex._policy_evaluator = evaluate
    ex._send = AsyncMock()
    assert await gate.decide(payload) is None
    ex._handle_session_update(
        {"sessionUpdate": "tool_call", "toolCallId": "c1", "kind": kind, "rawInput": arguments}
    )
    reviewer.assert_not_awaited()  # The hook leaves Copilot's review in charge.
    if answer == "timeout":
        monkeypatch.setattr(hook, "GATE_REVIEW_SECONDS", 0)
    if answer == "policy error":
        evaluate.side_effect = RuntimeError("policy unavailable")

    options = [
        {"optionId": "allow_once", "kind": "allow_once", "name": "Allow once"},
        {"optionId": "allow_always", "kind": "allow_always", "name": "Always allow"},
        {"optionId": "reject_once", "kind": "reject_once", "name": "Deny"},
    ]

    async def request(target: str | None, request_id: int, call_id: str = "c1") -> dict:
        call = {"toolCallId": call_id, "kind": kind, "rawInput": arguments}
        if target is not None:
            call = {
                "toolCallId": call_id,
                "title": "Access paths outside trusted directories",
                "kind": "read",
                "status": "pending",
                "rawInput": {"path": target},
                "locations": [{"path": target}],
            }
        params = {"toolCall": call, "options": options}
        await ex._respond_to_agent_request(
            {"method": "session/request_permission", "id": request_id, "params": params}
        )
        return ex._send.await_args.args[0]["result"]

    result = await request(
        changed_path if answer == "policy error" else path,
        0,
        "uncached" if answer == "unknown id" else "c1",
    )
    expected = "allow_once" if answer == "yes" else "reject_once"
    assert result["outcome"] == {"outcome": "selected", "optionId": expected}
    if answer == "unwatched":
        assert result["_meta"] == {"ai.omnigent/policyFeedback": feedback}
    if answer in ("no reviewer", "unknown id", "policy error"):
        reviewer.assert_not_awaited()
    else:
        reviewer.assert_awaited_once_with(
            f"{tool}: Access paths outside trusted directories",
            {"path": path, **arguments, "paths": paths},
            ["Allow once", "Deny"],
        )
        assert next(iter(reviewer.await_args.args[1])) == "path"
    assert evaluate.await_count == (2 if answer in ("policy error", "reused id") else 1)

    if answer == "yes":
        assert (await request(path, 1))["outcome"]["optionId"] == "allow_once"
        reviewer.assert_awaited_once()
        if tool == "glob":
            assert (await request(second_path, 3))["outcome"]["optionId"] == "reject_once"
            assert next(iter(reviewer.await_args.args[1].items())) == ("path", second_path)
            assert reviewer.await_count == 2
            evaluate.assert_awaited_once()
        else:
            assert (await request(None, 2))["outcome"]["optionId"] == "allow_once"
            evaluate.return_value = SimpleNamespace(action="POLICY_ACTION_DENY")
            assert (await request(changed_path, 3))["outcome"]["optionId"] == "reject_once"
            assert evaluate.await_count == 2
            phase, call = evaluate.await_args.args
            assert phase == "PHASE_TOOL_CALL"
            assert call["name"] == "sys_os_read"
            assert call["arguments"]["path"] == changed_path
            reviewer.assert_awaited_once()
        cards = reviewer.await_count
        assert (await request(None, 4))["outcome"]["optionId"] == "reject_once"
        assert reviewer.await_count == cards


async def test_assisted_path_request_recognizes_a_single_string_path() -> None:
    ex = executor()
    ex._policy_evaluator = AsyncMock(return_value=SimpleNamespace(action="POLICY_ACTION_ALLOW"))
    ex._elicitation_handler = AsyncMock(return_value=True)
    ex._send = AsyncMock()
    path = r"D:\sample\Beside"
    args = {"pattern": "*.notes", "paths": path}
    gate = assisted.AssistedGate(ex)
    assert await gate.decide({"toolName": "glob", "toolArgs": args, "toolCallId": "c1"}) is None
    params = {
        "toolCall": {
            "toolCallId": "c1",
            "kind": "read",
            "title": "Access Beside",
            "rawInput": {"path": path},
            "locations": [{"path": path}],
        },
        "options": [{"optionId": "yes", "kind": "allow_once"}],
    }
    await ex._respond_to_agent_request(
        {"method": "session/request_permission", "id": 0, "params": params}
    )
    ex._policy_evaluator.assert_awaited_once()
    ex._elicitation_handler.assert_awaited_once_with("glob: Access Beside", {"path": path, **args})
    assert ex._send.await_args.args[0]["result"]["outcome"]["optionId"] == "yes"


_UNATTENDED = {"unattended_rejection": True}


@pytest.mark.parametrize(
    "reason,data,feedback",
    [
        ("Too broad.", _UNATTENDED, True),
        ("", _UNATTENDED, False),
        ("Too broad.", None, False),
        ("Too broad.", {**_UNATTENDED, "more": 1}, False),
        (None, None, False),  # no refusal recorded
    ],
)
@pytest.mark.parametrize("allow", [True, False])
@pytest.mark.parametrize("option_id", [None, "always", "made-up"])
@pytest.mark.parametrize("once", [True, False])
def test_an_outcome_differs_from_upstreams_only_for_an_unattended_refusal(
    reason: str | None, data: dict | None, feedback: bool, allow: bool, option_id, once: bool
) -> None:
    from omnigent.inner.tool_event_wrappers import POLICY_REFUSAL

    params = {
        "options": [
            {"kind": "allow_always", "optionId": "always"},
            {"kind": "allow_once", "optionId": "yes"},
            {"kind": "reject_always", "optionId": "never"},
            *([{"kind": "reject_once", "optionId": "no"}] if once else []),
        ]
    }
    upstream = AcpExecutor._permission_outcome.__wrapped__  # type: ignore[attr-defined]
    expected = upstream(params, allow=allow, option_id=option_id)
    if feedback:
        outcome = {"outcome": "selected", "optionId": "no"} if once else {"outcome": "cancelled"}
        expected = {"outcome": outcome, "_meta": {"ai.omnigent/policyFeedback": reason}}
    refusal = None if reason is None else SimpleNamespace(reason=reason, data=data)
    token = POLICY_REFUSAL.set(refusal)
    try:
        got = AcpExecutor._permission_outcome(params, allow=allow, option_id=option_id)
        assert got == expected
        assert POLICY_REFUSAL.get() is None
    finally:
        POLICY_REFUSAL.reset(token)


async def test_the_refusal_is_read_after_the_decision_and_answers_one_request() -> None:
    order: list[object] = []
    verdicts = iter(
        [
            SimpleNamespace(action="POLICY_ACTION_DENY", reason="Too broad.", data=_UNATTENDED),
            SimpleNamespace(action="POLICY_ACTION_ALLOW", reason="", data=None),
        ]
    )

    async def evaluate(phase: str, data: dict) -> object:
        order.append("policy")
        return next(verdicts)

    async def decline(name: str, arguments: dict) -> bool:
        order.append("person")
        return False

    async def send(message: dict) -> None:
        order.append(message["result"].get("_meta", "no feedback"))

    ex = AcpExecutor(AcpAgentConfig(command="example"))
    ex._policy_evaluator, ex._elicitation_handler, ex._send = evaluate, decline, send
    params = {"toolCall": COMMAND, "options": [{"kind": "reject_once", "optionId": "no"}]}
    for request_id in (1, 2):
        await ex._respond_to_agent_request(
            {"method": "session/request_permission", "id": request_id, "params": params}
        )
    assert order == [
        "policy",
        {"ai.omnigent/policyFeedback": "Too broad."},
        "policy",
        "person",
        "no feedback",
    ]


_HOOKS = '{"hooks": {"%s": [{"type": "command", "bash": "true"}]}}'


@pytest.mark.parametrize(
    ("name", "text", "answers"),
    [
        (".github/hooks/r.json", _HOOKS % "preToolUse", True),
        (".github/hooks/r.json", _HOOKS % "permissionRequest", True),
        (".github/hooks/r.json", "{", True),
        (".github/hooks/a/b/R.JSON", _HOOKS % "preToolUse", True),
        (".github/copilot/settings.json", _HOOKS % "PreToolUse", True),
        (".claude/settings.json", _HOOKS % "PermissionRequest", True),
        (".claude/settings.json", '{"hookDirectories": ["more"]}', True),
        (".claude/settings.json", '{"enabledPlugins": {"p@m": true}}', True),
        # These cannot approve a call, so Copilot's own review stays.
        (".github/hooks/r.json", _HOOKS % "postToolUse", False),
        (".claude/settings.json", '{"hooks": {}, "enabledPlugins": {}}', False),
        ("hooks/r.json", _HOOKS % "preToolUse", False),
    ],
)
@pytest.mark.parametrize(
    ("mode", "execution"),
    [
        ("assisted", "agent"),
        ("manual", "plan"),
        ("manual", "autopilot"),
        ("allow-all", "agent"),
        ("allow-all", "plan"),
    ],
)
async def test_a_person_decides_where_a_repository_hook_could_approve_a_gated_call(
    mode: str,
    execution: str,
    name: str,
    text: str,
    answers: bool,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr(hook, "opted_in", lambda _: False)
    monkeypatch.setenv("HARNESS_COPILOT_EXECUTION_MODE", execution)
    path = tmp_path / name
    path.parent.mkdir(parents=True)
    path.write_text(text, encoding="utf-8")
    config = AcpAgentConfig(command="copilot --acp", permission_mode=mode)
    ex = AcpExecutor(config, cwd=str(tmp_path))
    ex._policy_evaluator = AsyncMock(return_value=SimpleNamespace(action="POLICY_ACTION_ALLOW"))
    ex._elicitation_handler = AsyncMock(return_value=True)
    ex._send = AsyncMock()
    gate = ex._copilot_gate = assisted.AssistedGate(ex)
    gate.port = 1
    asks = answers and mode != "allow-all"
    env = ex._build_spawn_env()
    assert env[hook.ASK_ALL_ENV] == "1" and env[hook.GATE_PORT_ENV] == "1"
    hook.note_prompt_hook(ex)  # the prompt hook runs before any request
    payload = {"toolName": "bash", "toolArgs": COMMAND["rawInput"], "toolCallId": "c1"}
    assert await gate.decide(payload) is None
    assert ex._elicitation_handler.await_count == asks
    if asks or mode == "assisted":
        options = [
            {"kind": "allow_once", "optionId": "yes"},
            {"kind": "reject_once", "optionId": "no"},
        ]
        request = {"toolCall": {**COMMAND, "toolCallId": "c1"}, "options": options}
        await ex._respond_to_agent_request(
            {"method": "session/request_permission", "id": 0, "params": request}
        )
        [[message]] = [call.args for call in ex._send.await_args_list]
        assert message["result"]["outcome"]["optionId"] == "yes"
        # The earlier approval is reused; otherwise the CLI's request shows one card.
        ex._elicitation_handler.assert_awaited_once()
    ex._policy_evaluator.assert_awaited_once()
    hook.drop_plugin(ex)


@pytest.mark.parametrize("execution", ["plan", "autopilot"])
async def test_manual_session_in_a_non_agent_mode_gets_the_gate(
    execution: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("HARNESS_COPILOT_EXECUTION_MODE", execution)
    monkeypatch.setenv("COPILOT_HOME", str(tmp_path))
    monkeypatch.setattr(hook, "opted_in", lambda _: False)
    monkeypatch.setattr(cli_modes, "check_program", lambda *_argv: None)
    ex = executor("manual")
    ex._policy_evaluator = AsyncMock()
    started = AsyncMock()
    await cli_modes.wrap_start(started)(ex)
    try:
        started.assert_awaited_once()
        env = ex._build_spawn_env()
        assert env[hook.GATE_PORT_ENV] == str(ex._copilot_gate.port)
    finally:
        await assisted.wrap_close(AsyncMock())(ex)


@pytest.mark.parametrize("failure", ["parked evaluator", "slow card", "card error"])
async def test_the_gate_denies_before_the_hook_gives_up(
    failure: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The server parks an ASK until its own 24 h limit, so the whole decision is bound."""
    monkeypatch.setattr(assisted, "GATE_REVIEW_SECONDS", 0.05)
    ex = executor("allow-all")

    async def evaluator(_phase: str, _call: dict) -> SimpleNamespace:
        if failure == "parked evaluator":
            await asyncio.Event().wait()
        return SimpleNamespace(action="POLICY_ACTION_ASK")

    async def reviewer(_name: str, _arguments: dict) -> bool:
        if failure == "card error":
            raise RuntimeError("the card could not be shown")
        await asyncio.sleep(5)
        return True

    ex._policy_evaluator = evaluator
    ex._elicitation_handler = reviewer
    output = await assisted.AssistedGate(ex).decide({"toolName": "bash", "toolArgs": "{}"})
    assert output["permissionDecision"] == "deny"
    assert hook.GATE_REVIEW_SECONDS < hook._HOOK_WAIT_SECONDS


@pytest.mark.parametrize("mode", ["manual", "allow-all"])
async def test_a_spec_mode_without_enrolment_does_nothing(
    mode: str, copilot, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("HARNESS_COPILOT_EXECUTION_MODE")
    ex, prompts = copilot(mode)
    events = await turn(ex, "hello")
    assert type(events[-1]).__name__ == "TurnComplete"
    assert sent(prompts) == ["hello"] and not getattr(ex, hook._GATED_ATTR)


async def test_a_spec_manual_session_keeps_its_old_checks(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Without enrolment a manual session still drops the CLI's own blanket env and flags."""
    monkeypatch.delenv("HARNESS_COPILOT_EXECUTION_MODE")
    monkeypatch.setenv("COPILOT_HOME", str(tmp_path))
    monkeypatch.setenv("COPILOT_ALLOW_ALL", "1")
    monkeypatch.setenv("COPILOT_ASSISTED_APPROVAL", "1")
    monkeypatch.setattr(hook, "opted_in", lambda _: False)
    ex = AcpExecutor(
        AcpAgentConfig(
            command="copilot --acp",
            permission_mode="manual",
            env_passthrough=("COPILOT_ALLOW_ALL", "COPILOT_ASSISTED_APPROVAL"),
        )
    )
    env = ex._build_spawn_env()
    assert "COPILOT_ALLOW_ALL" not in env and "COPILOT_ASSISTED_APPROVAL" not in env
    ex._argv.append("--yolo")
    with pytest.raises(hook.HookUnavailableError, match="already sets a permission mode"):
        await ex._start_process()


@pytest.mark.parametrize(
    "command",
    [
        "/compact",  # the permissions change
        "/delegate",  # the CLI reports autopilot during the turn
        "/late",  # the report arrives after the prompt's reply
        "/silent",  # no report, and asking again keeps autopilot
        "/mute",  # no report, and asking again gets an error
    ],
)
async def test_a_slash_turn_that_leaves_the_modes_stops_the_session(
    copilot, monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    monkeypatch.setenv("HARNESS_COPILOT_EXECUTION_MODE", "plan")
    ex, _ = copilot()
    events = await turn(ex, command)
    names = [type(e).__name__ for e in events]
    assert names[-1] == "ExecutorError" and "TurnComplete" not in names
    assert "changed the modes" in events[-1].message


async def test_an_ordinary_turn_that_moves_to_autopilot_stops_at_the_report(copilot) -> None:
    ex, prompts = copilot()
    events = await turn(ex, "switch to autopilot")
    # Nothing the CLI did after the report reaches the session.
    assert [type(e).__name__ for e in events] == ["ExecutorError"]
    assert "changed the modes" in events[0].message
    # The next turn starts a fresh process in the chosen modes.
    assert type((await turn(ex, "hello"))[-1]).__name__ == "TurnComplete"
    assert sent(prompts)[-3:] == ["/permissions default", "/permissions show", "hello"]


async def test_a_move_reported_after_the_turn_stops_the_next_one_before_its_prompt(
    copilot,
) -> None:
    ex, prompts = copilot()
    await turn(ex, "first")
    option = {"id": "mode", "currentValue": f"{MODE_URL}autopilot"}
    update = {"sessionUpdate": "config_option_update", "configOptions": [option]}
    ex._queue.put_nowait({"method": "session/update", "params": {"update": update}})
    events = await turn(ex, "hello")
    assert [type(e).__name__ for e in events] == ["ExecutorError"]
    assert "changed the modes" in events[0].message
    assert sent(prompts)[-1] == "first"


@pytest.mark.parametrize(
    "execution,reported,shown",
    [
        ("agent", "plan", "plan"),
        ("autopilot", "autopilot", "manual+autopilot"),
        ("", "autopilot", None),  # not enrolled
    ],
)
async def test_a_turn_may_report_a_mode_the_session_allows(
    copilot, monkeypatch: pytest.MonkeyPatch, execution: str, reported: str, shown: str | None
) -> None:
    monkeypatch.setenv("HARNESS_COPILOT_EXECUTION_MODE", execution)
    ex, _ = copilot()
    events = await turn(ex, f"switch to {reported}")
    assert type(events[-1]).__name__ == "TurnComplete"
    # The last report is the mode that the page shows.
    reports = [event.mode for event in events if isinstance(event, ModeReport)]
    assert (reports[-1] if reports else None) == shown


@pytest.mark.parametrize("text", ["switch to agent", "/leave"])
async def test_an_unsolicited_agent_report_is_not_plan_approval(
    copilot, monkeypatch: pytest.MonkeyPatch, text: str
) -> None:
    monkeypatch.setenv("HARNESS_COPILOT_EXECUTION_MODE", "plan")
    ex, prompts = copilot()
    events = await turn(ex, text)
    assert isinstance(events[-1], ExecutorError)
    assert not any(event.plan_left for event in events if isinstance(event, ModeReport))
    assert type((await turn(ex, "go on"))[-1]).__name__ == "TurnComplete"
    assert sent(prompts).count(f"set:{MODE_URL}plan") == 2


@pytest.mark.parametrize("source", ["native", "relay"])
@pytest.mark.parametrize(
    "answer",
    ["yes", "slash", "feedback", "no", "unwatched", "late", "changed", "interrupted", "question"],
)
async def test_acp_plan_only_runs_after_a_current_card_accept(
    source: str, answer: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnigent.inner.executor import TurnComplete
    from omnigent.runtime.tool_events import PolicyToolCall
    from omnigent.server.schemas import ElicitationResult

    monkeypatch.setenv("HARNESS_COPILOT_EXECUTION_MODE", "plan")
    ex = executor("manual")
    ex._session_id = "planning"
    ex._active_prompt_request_id = 14
    ex._pending[14] = asyncio.get_running_loop().create_future()
    cli_modes.note_mode(ex, [{"id": "mode", "currentValue": MODE_URL + "plan"}])
    ex._send = AsyncMock()
    ex.close = AsyncMock()
    shown = SHOWN["allow-all"] if answer == "changed" else None
    peer = FakeCopilot(ex, policy="manual", shown=shown)

    async def rpc(method, params):
        return await peer.call(ex, method, params)

    ex._rpc = rpc
    turns = []

    async def reviewer(_id, params):
        assert params.model_extra["exit_plan_mode"] == {"plan": "Review this plan"}
        assert params.phase == "pre_tool_use"
        if answer == "late":
            ex._active_prompt_request_id = 15
        if answer == "interrupted":
            hook.stop_turn(ex)
        if answer == "feedback":
            return ElicitationResult(
                action="decline", content={"feedback": "Add a rollback step."}
            )
        if answer == "no":
            return ElicitationResult(action="decline")
        if answer == "unwatched":
            return ElicitationResult(
                action="cancel", content={"unattended_rejection": "No watcher"}
            )
        return ElicitationResult(action="accept")

    ex._form_elicitation_handler = AsyncMock(side_effect=reviewer)

    async def original(owner, messages):
        text = messages[-1]["content"]
        turns.append(text)
        if answer == "slash" and len(turns) == 1:
            await cli_modes.wrap_send(owner._send)(
                owner, {"method": "session/prompt", "params": {"prompt": [{"text": text}]}}
            )
        if answer == "feedback" and len(turns) == 2:
            assert cli_modes.in_plan(owner)
        if len(turns) == 1 and answer != "question":
            if source == "native":
                hook.note_judged(
                    owner,
                    "plan",
                    "exit_plan_mode",
                    PolicyToolCall("exit_plan_mode", {"summary": "Review this plan"}),
                )
                params = {
                    "sessionId": "planning",
                    "toolCall": {"kind": "switch_mode", "toolCallId": "plan"},
                }
                request = {"method": "session/request_permission", "id": 25, "params": params}
                await owner._respond_to_agent_request(request)
                await owner._respond_to_agent_request(request)
                assert owner._send.await_args.args[0]["result"]["outcome"] == {
                    "outcome": "cancelled"
                }
            else:
                owner._tool_executor = AsyncMock()

                def capture(executor):
                    assert any(tool["name"] == "submit_plan" for tool in executor._omnigent_tools)
                    return executor._tool_executor

                submit = copilot_acp_plan._relay(capture, None)(owner)
                assert "result" in await submit("submit_plan", {"plan": "Review this plan"})
                assert "error" in await submit("submit_plan", {"plan": "Replacement"})
            owner._pending.pop(14)
        yield TurnComplete()

    text = "/plan Plan this" if answer == "slash" else "Plan this"
    events = [
        e async for e in cli_modes.wrap_run_turn(original)(ex, [{"role": "user", "content": text}])
    ]
    approved = answer in {"yes", "slash"}
    assert len(turns) == (2 if approved or answer == "feedback" else 1)
    if answer == "feedback":
        assert "did not approve the plan" in turns[1]
        assert "Add a rollback step." in turns[1]
    assert ex._form_elicitation_handler.await_count == (0 if answer == "question" else 1)
    assert any(e.plan_left for e in events if isinstance(e, ModeReport)) == approved
    slash_check = ["/permissions show", "mode:plan"] if answer == "slash" else []
    approval_check = ["mode:agent", "/permissions show"] if approved or answer == "changed" else []
    assert peer.sent == slash_check + approval_check
    assert ex.close.await_count == (1 if answer == "changed" else 0)


async def test_plan_cannot_exit_to_autopilot(copilot, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HARNESS_COPILOT_EXECUTION_MODE", "plan")
    ex, _ = copilot("allow-all")
    await turn(ex, "hello")
    params = {"options": plan_exit_params()["options"][:1]}
    await ex._respond_to_agent_request(
        {"method": "session/request_permission", "id": 8, "params": params}
    )
    assert not params["options"]
    assert isinstance((await turn(ex, "switch to autopilot"))[-1], ExecutorError)


async def test_a_slash_turn_without_a_report_asks_the_mode_once(
    copilot, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HARNESS_COPILOT_EXECUTION_MODE", "plan")
    ex, prompts = copilot()
    events = await turn(ex, "/context")
    assert type(events[-1]).__name__ == "TurnComplete"
    # The question after the command follows the start-up change to plan.
    assert sent(prompts)[-3:] == ["/context", "/permissions show", f"set:{MODE_URL}plan"]


async def test_a_report_that_names_the_mode_needs_no_question(
    copilot, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HARNESS_COPILOT_EXECUTION_MODE", "plan")
    ex, prompts = copilot()
    events = await turn(ex, "/echo")
    assert type(events[-1]).__name__ == "TurnComplete"
    assert sent(prompts)[-2:] == ["/echo", "/permissions show"]


def plan_exit_params() -> dict:
    return {
        "options": [
            {
                "optionId": "exit-autopilot",
                "name": "Exit plan and run autopilot",
                "kind": "allow_once",
            },
            {
                "optionId": "exit-interactive",
                "name": "Exit plan, ask me as I go",
                "kind": "allow_once",
            },
        ]
    }


@pytest.mark.parametrize("mode,execution", [("manual", "plan"), ("allow-all", "plan")])
async def test_plan_exit_never_goes_to_autopilot_without_the_hook_and_prefers_interactive(
    mode: str, execution: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HARNESS_COPILOT_EXECUTION_MODE", execution)
    ex = executor(mode)
    ex._send = AsyncMock()
    # The protocol names no tool for a plan exit, so a person approves it in every mode.
    ex._elicitation_handler = AsyncMock(return_value=True)
    request = {"method": "session/request_permission", "id": 5, "params": plan_exit_params()}
    await ex._respond_to_agent_request(request)
    result = ex._send.await_args.args[0]["result"]["outcome"]
    assert result == {"outcome": "selected", "optionId": "exit-interactive"}


AUTOPILOT = {"optionId": "exit-autopilot", "name": "Run autopilot", "kind": "allow_once"}
INTERACTIVE = {"optionId": "exit-interactive", "name": "Ask me", "kind": "allow_always"}
EXIT_ONLY = {"optionId": "exit-only", "name": "Just exit", "kind": "allow_once"}


async def test_uncorrelated_plan_exit_does_not_show_a_generic_card(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HARNESS_COPILOT_EXECUTION_MODE", "plan")
    ex = executor()
    ex._send = AsyncMock()
    ex._elicitation_handler = AsyncMock(return_value=True)
    params = plan_exit_params()
    params["toolCall"] = {"toolCallId": "c1", "kind": "switch_mode", "title": "Exit plan"}
    params["options"].append(EXIT_ONLY)
    await ex._respond_to_agent_request(
        {"method": "session/request_permission", "id": 6, "params": params}
    )
    ex._elicitation_handler.assert_not_awaited()
    assert ex._send.await_args.args[0]["result"]["outcome"] == {"outcome": "cancelled"}


@pytest.mark.parametrize(
    "mode,options,chosen",
    [
        # The kind decides first, so an allow_once autopilot must not beat the others.
        ("allow-all", [AUTOPILOT, INTERACTIVE], "exit-interactive"),
        ("allow-all", [INTERACTIVE, AUTOPILOT], "exit-interactive"),
        ("allow-all", [AUTOPILOT, EXIT_ONLY], "exit-only"),
        ("allow-all", [AUTOPILOT], None),
        ("manual", [AUTOPILOT, INTERACTIVE], "exit-interactive"),
    ],
)
async def test_an_autopilot_option_never_wins_the_pick_by_kind(
    mode: str, options: list[dict], chosen: str | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HARNESS_COPILOT_EXECUTION_MODE", "plan")
    if mode == "manual":
        monkeypatch.delenv("HARNESS_COPILOT_EXECUTION_MODE")
    ex = executor(mode)
    ex._send = AsyncMock()
    ex._elicitation_handler = AsyncMock(return_value=True)
    await ex._respond_to_agent_request(
        {"method": "session/request_permission", "id": 7, "params": {"options": options}}
    )
    outcome = ex._send.await_args.args[0]["result"]["outcome"]
    assert outcome == (
        {"outcome": "selected", "optionId": chosen} if chosen else {"outcome": "cancelled"}
    )


async def test_a_session_without_the_hook_is_never_offered_autopilot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("HARNESS_COPILOT_EXECUTION_MODE")
    ex = AcpExecutor(AcpAgentConfig(command="copilot --acp"))
    ex._send = AsyncMock()
    ex._elicitation_handler = AsyncMock(return_value=True)
    params = {"options": plan_exit_params()["options"][:1]}
    await ex._respond_to_agent_request(
        {"method": "session/request_permission", "id": 6, "params": params}
    )
    assert ex._send.await_args.args[0]["result"]["outcome"] == {"outcome": "cancelled"}


@pytest.mark.parametrize(
    "text,expected",
    [
        ("/permissions", True),
        ("   \u200b\u2060\ufeff  /YOLO", True),
        ("\uff0fautopilot", True),
        ("/permit", False),
        ("/goal ship it", True),
        ("\u200b/GOAL", True),
        ("/goal-review", False),
        ("hello /permissions", False),
    ],
)
def test_only_the_start_of_a_prompt_is_read(text: str, expected: bool) -> None:
    from omnigent._fork import copilot_modes as modes

    assert modes.starts_with_mode_command(text) is expected


def test_a_long_prompt_is_checked_by_its_start_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    import unicodedata

    from omnigent._fork import copilot_modes as modes

    seen: list[int] = []
    normalize = unicodedata.normalize
    monkeypatch.setattr(
        unicodedata,
        "normalize",
        lambda form, text: seen.append(len(text)) or normalize(form, text),
    )
    assert not modes.starts_with_mode_command("plain " * 1_000_000)
    assert seen == [64]
