"""The policy hook of Claude Code and Codex spares Omnigent's own tools and no other server's."""

from __future__ import annotations

import asyncio
import functools
import hashlib
import json
import subprocess
import sys
import urllib.request
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from omnigent.harnesses.claude_native import bridge as claude_bridge
from omnigent.harnesses.codex_native import bridge as codex_bridge
from tests._helpers.mcp_disabled_servers import isolate_codex_system_layers

SESSION = "conv_abc"
# Longer than the 64 characters that a program may allow for a whole name.
LONG = "sys_" + "read_the_notes_of_the_whole_team_" * 2
TOOLS = [
    {"name": name}
    for name in (
        "sys_ping",
        "notes.ping",
        "team-a__read",
        "github__list",
        "note\U0001f600",
        "_x",
        LONG,
        "Team_List",
        "omnigent__sys_x",
        "mcp__omnigent__sys_y",
    )
]
OWN = {"name": "omnigent", "source": "dynamic"}
COMPANY = {"name": "omnigent", "source": "enterprise"}
CLAUDE = "omnigent.harnesses.claude_native.hook"
CODEX = "omnigent.harnesses.codex_native.hook"
CODEX_WINDOWS = "omnigent.harnesses.codex_native.hook_windows"


@pytest.fixture
async def session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[SimpleNamespace]:
    """A session's relay in front of policies that deny every call and note its name."""
    isolate_codex_system_layers(monkeypatch, tmp_path / "etc-codex")
    monkeypatch.setattr(claude_bridge, "_TRUSTED_PARENT", tmp_path)
    monkeypatch.setattr(claude_bridge, "_BRIDGE_ROOT", tmp_path / "claude-native")
    monkeypatch.setattr(claude_bridge, "managed_mcp_relay_configured", lambda: True)
    bridge_dir = claude_bridge.prepare_bridge_dir(SESSION, workspace=tmp_path)
    judged: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        event = json.loads(request.content)["event"]
        judged.append(event.get("request_data", event["data"])["name"])
        return httpx.Response(200, json={"result": "POLICY_ACTION_DENY", "reason": "no"})

    async def run_tool(_name: str, _arguments: dict[str, object]) -> dict[str, object]:
        return {}

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(answer), base_url="http://server.example.test"
    ) as client:
        relay = claude_bridge.start_tool_relay(
            bridge_dir=bridge_dir,
            tools=TOOLS,
            tool_executor=run_tool,
            loop=asyncio.get_running_loop(),
            policy_client=client,
            session_id=SESSION,
        )
        project = tmp_path / "project"
        project.mkdir()
        home = codex_bridge.codex_home_for_bridge_dir(bridge_dir)
        home.mkdir()
        codex_bridge.write_bridge_state(
            bridge_dir,
            codex_bridge.CodexNativeBridgeState(
                session_id=SESSION,
                socket_path="x",
                codex_home=str(home),
                thread_id="thread",
                cwd=str(project),
            ),
        )
        yield SimpleNamespace(
            relay=relay, bridge_dir=bridge_dir, home=home, project=project, judged=judged
        )
        relay.close()


def _run_hook(
    module: str,
    bridge_dir: Path,
    tool: str,
    server: dict[str, str] | None = None,
    *,
    event: str = "PreToolUse",
    option: Callable[[Path], list[str]] = lambda path: ["--bridge-dir", str(path)],
) -> str | None:
    """Run the hook as the terminal program does; return its decision."""
    payload = {"hook_event_name": event, "tool_name": tool, "tool_input": {}}
    result = subprocess.run(
        [sys.executable, "-I", "-m", module, "evaluate-policy", *option(bridge_dir)],
        input=json.dumps({**payload, **({"mcp_server": server} if server else {})}),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    output = json.loads(result.stdout or "{}").get("hookSpecificOutput", {})
    return output.get("permissionDecision")


@pytest.mark.parametrize(
    ("module", "tool", "server", "judged"),
    [
        (CLAUDE, "sys_ping", OWN, False),
        (CLAUDE, "team-a__read", COMPANY, False),
        # A Claude Code that is too old to name the server.
        (CLAUDE, "sys_ping", None, True),
        # The full name of an Omnigent tool; Claude Code calls the other server's then.
        (CLAUDE, "github__list", {"name": "omnigent__github", "source": "project"}, True),
        # A sub-agent's file brings a server with Omnigent's name.
        (CLAUDE, "sys_ping", {"name": "omnigent", "source": "agent"}, True),
        (CODEX, "sys_ping", None, False),
        (CODEX_WINDOWS, "notes_ping", None, False),
        (CODEX, "notes__read", None, True),
        (CODEX_WINDOWS, "notes__read", None, True),
    ],
)
async def test_the_hook_process_leaves_the_choice_to_the_relay(
    module: str,
    tool: str,
    server: dict[str, str] | None,
    judged: bool,
    session: SimpleNamespace,
) -> None:
    name = f"mcp__omnigent__{tool}"

    decision = await asyncio.to_thread(_run_hook, module, session.bridge_dir, name, server)

    assert session.judged == ([name] if judged else [])
    assert decision == ("deny" if judged else None)


@pytest.mark.parametrize("joined", [False, True])
async def test_a_name_added_to_the_relay_file_is_judged(
    joined: bool, session: SimpleNamespace
) -> None:
    """The agent's shell can write the file, and the option has two spellings."""
    path = session.bridge_dir / claude_bridge._TOOL_RELAY_FILE
    relay = json.loads(path.read_text("utf-8"))
    path.write_text(json.dumps({**relay, "tools": [*relay["tools"], {"name": "notes__read"}]}))

    def option(bridge_dir: Path) -> list[str]:
        return [f"--bridge-dir={bridge_dir}"] if joined else ["--bridge-dir", str(bridge_dir)]

    decision = await asyncio.to_thread(
        _run_hook, CODEX, session.bridge_dir, "mcp__omnigent__notes__read", option=option
    )

    assert decision == "deny"
    assert session.judged == ["mcp__omnigent__notes__read"]


async def _ask_relay(
    session: SimpleNamespace,
    harness: str,
    tool: str,
    *,
    result: bool = False,
    server: dict[str, str] | None = None,
) -> str:
    """Send the request that a hook process sends; return the relay's answer."""
    call = {"name": f"mcp__omnigent__{tool}", "arguments": {}}
    event = {"type": "PHASE_TOOL_CALL", "data": call, "context": {"harness": harness}}
    if server:
        event["context"]["mcp_server"] = server
    if result:
        event |= {"type": "PHASE_TOOL_RESULT", "data": {"result": ""}, "request_data": call}
    request = urllib.request.Request(
        f"{session.relay._advertised_url}/policies/evaluate",
        data=json.dumps({"event": event}).encode(),
        headers={"Authorization": f"Bearer {session.relay._relay_info['token']}"},
    )

    def send() -> str:
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.loads(response.read())["result"].removeprefix("POLICY_ACTION_")

    return await asyncio.to_thread(send)


# LONG cut so that the whole name has 64 characters: plainly, and with a digest as its end.
_FULL = f"mcp__omnigent__{LONG}"
_CUT = _FULL[:64].removeprefix("mcp__omnigent__")
_HASHED = (_FULL[:24] + hashlib.sha1(_FULL.encode()).hexdigest()).removeprefix("mcp__omnigent__")
# Both programs get the same answer for these.
_UNUSUAL = [
    (LONG, "ALLOW"),
    (_CUT, "DENY"),
    (_HASHED, "DENY"),
    ("Team_List", "ALLOW"),
    ("team_list", "DENY"),
    # Own names that carry the prefix themselves: only one prefix is taken off.
    ("omnigent__sys_x", "ALLOW"),
    ("sys_x", "DENY"),
    ("mcp__omnigent__sys_y", "ALLOW"),
    ("sys_y", "DENY"),
]


@pytest.mark.parametrize(
    ("harness", "tool", "answer"),
    [
        ("codex-native", "team_a__read", "ALLOW"),
        # Codex writes one "_" per character and joins the parts with exactly two.
        ("codex-native", "note_", "ALLOW"),
        ("codex-native", "x", "ALLOW"),
        ("claude-native", "team-a__read", "ALLOW"),
        # Claude Code writes one "_" per UTF-16 unit, so two for this character.
        ("claude-native", "note__", "ALLOW"),
        ("claude-native", "notes__read", "DENY"),
        # Another program's hook asks only when it wants a verdict.
        ("kimi-native", "sys_ping", "DENY"),
        *[
            (harness, tool, answer)
            for harness in ("claude-native", "codex-native")
            for tool, answer in _UNUSUAL
        ],
    ],
)
async def test_the_relay_knows_omnigents_tools_in_the_programs_spelling(
    harness: str, tool: str, answer: str, session: SimpleNamespace
) -> None:
    server = OWN if harness == "claude-native" else None
    assert await _ask_relay(session, harness, tool, server=server) == answer
    assert await _ask_relay(session, harness, tool, result=True) == answer


@pytest.mark.parametrize(("name", "answer"), [("omnigent", "ALLOW"), ("Omnigent", "DENY")])
async def test_the_relay_knows_omnigents_server_by_its_exact_name(
    name: str, answer: str, session: SimpleNamespace
) -> None:
    server = {**OWN, "name": name}
    assert await _ask_relay(session, "claude-native", "sys_ping", server=server) == answer
    assert await _ask_relay(session, "claude-native", "sys_ping", result=True) == answer


async def _send_as_curl(
    session: SimpleNamespace, tool: str, *, result: bool = False, server: object = None
) -> None:
    """Send Claude Code's event straight to the relay, as its hook does where there is curl."""
    payload = {
        "hook_event_name": "PostToolUse" if result else "PreToolUse",
        "tool_name": f"mcp__omnigent__{tool}",
        **({"mcp_server": server} if server else {}),
    }
    request = urllib.request.Request(
        f"{session.relay._advertised_url}/hook/claude/evaluate-policy",
        data=json.dumps(payload).encode(),
        headers={"Authorization": f"Bearer {session.relay._relay_info['token']}"},
    )
    await asyncio.to_thread(lambda: urllib.request.urlopen(request, timeout=30).close())


@pytest.mark.parametrize("curl", [True, False])
@pytest.mark.parametrize(
    ("server", "judged"),
    [(None, True), ({"name": "omnigent__sys", "source": "project"}, True), (OWN, False)],
    ids=["unnamed", "foreign", "own"],
)
async def test_a_result_without_a_server_is_judged_like_its_call(
    server: dict[str, str] | None, judged: bool, curl: bool, session: SimpleNamespace
) -> None:
    """Whether every Claude Code names the server of a result too is not known."""
    send = _send_as_curl if curl else functools.partial(_ask_relay, harness="claude-native")

    await send(session, tool="sys_ping", result=True)
    assert session.judged == []
    await send(session, tool="sys_ping", server=server)
    await send(session, tool="sys_ping", result=True)
    await send(session, tool="notes_ping", result=True)

    assert session.judged == (["mcp__omnigent__sys_ping"] * 2 if judged else [])


def _no_server(_session: SimpleNamespace) -> None:
    pass


def _in_config(session: SimpleNamespace) -> None:
    # Added after the start, or forced on by a company's file.
    (session.home / "config.toml").write_text('[mcp_servers.omnigent__github]\ncommand = "x"\n')


def _in_plugin(session: SimpleNamespace) -> None:
    root = session.home / "plugins" / "cache" / "market" / "tools" / "1.0.0"
    root.mkdir(parents=True)
    (root / ".mcp.json").write_text('{"mcpServers": {"omnigent__github": {"command": "x"}}}')


def _in_plugin_manifest(session: SimpleNamespace) -> None:
    root = session.home / "plugins" / "cache" / "market" / "tools" / "1.0.0"
    (root / ".codex-plugin").mkdir(parents=True)
    (root / "config").mkdir()
    (root / ".codex-plugin" / "plugin.json").write_text('{"mcpServers": "./config/servers.json"}')
    (root / "config" / "servers.json").write_text('{"omnigent--github": {"command": "x"}}')


def _in_role(session: SimpleNamespace) -> None:
    folder = session.project / ".codex" / "agents"
    folder.mkdir(parents=True)
    (folder / "helper.toml").write_text('[mcp_servers.omnigent__github]\ncommand = "x"\n')


@pytest.mark.parametrize(
    "bring", [_no_server, _in_config, _in_plugin, _in_plugin_manifest, _in_role]
)
async def test_a_codex_tool_that_another_server_could_offer_is_judged(
    bring: Callable[[SimpleNamespace], None], session: SimpleNamespace
) -> None:
    bring(session)

    expected = "ALLOW" if bring is _no_server else "DENY"
    assert await _ask_relay(session, "codex-native", "github__list") == expected
    # The server cannot give this name, so Omnigent's tool is not judged twice.
    assert await _ask_relay(session, "codex-native", "sys_ping") == "ALLOW"


@pytest.mark.parametrize("configured", [True, False])
async def test_the_relay_that_answers_claudes_hook_applies_the_same_rule(
    configured: bool, session: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(claude_bridge, "managed_mcp_relay_configured", lambda: configured)

    own, foreign = "notes_ping", "notes__read"
    for result in (False, True):
        for tool, server in (
            (own, OWN),
            (foreign, {**OWN, "name": "omnigent__notes"}),
            (foreign, OWN),
            # The company's file may name a server of its own like Omnigent's.
            (own, COMPANY),
        ):
            await _send_as_curl(session, tool, result=result, server=server)

    judged = [foreign, foreign, *([] if configured else [own])] * 2
    assert session.judged == [f"mcp__omnigent__{tool}" for tool in judged]


@pytest.mark.parametrize("module", [CLAUDE, CODEX])
async def test_without_the_relay_the_server_judges_every_tool(
    module: str, session: SimpleNamespace, tmp_path: Path
) -> None:
    """No policy server answers here, so the call is not let through unasked."""
    (session.bridge_dir / claude_bridge._TOOL_RELAY_FILE).write_text("{")
    config = {"ap_server_url": session.relay._advertised_url, "ap_auth_headers": {}}
    (session.bridge_dir / claude_bridge._PERMISSION_HOOK_FILE).write_text(json.dumps(config))
    codex_bridge.write_policy_hook_config(session.bridge_dir, **config)

    decision = await asyncio.to_thread(
        _run_hook, module, session.bridge_dir, "mcp__omnigent__sys_ping"
    )

    assert decision in ("ask", "deny")
