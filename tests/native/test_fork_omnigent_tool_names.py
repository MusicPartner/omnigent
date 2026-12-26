"""The policy hook of Claude Code and Codex spares Omnigent's own tools and no other server's."""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import threading
import urllib.request
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx
import pytest

from omnigent.harnesses.claude_native import bridge as claude_bridge
from omnigent.harnesses.codex_native import bridge as codex_bridge

SESSION = "conv_abc"
TOOLS = [{"name": name} for name in ("sys_ping", "notes.ping", "team-a__read", "github__list")]
OWN = {"name": "omnigent", "source": "dynamic"}
CLAUDE = "omnigent.harnesses.claude_native.hook"
CODEX = "omnigent.harnesses.codex_native.hook"
CODEX_WINDOWS = "omnigent.harnesses.codex_native.hook_windows"


class _Policies(BaseHTTPRequestHandler):
    """Deny every call, and note which ones were asked about."""

    judged: list[str]

    def do_POST(self) -> None:
        event = json.loads(self.rfile.read(int(self.headers["Content-Length"])))["event"]
        self.judged.append(event.get("request_data", event["data"])["name"])
        body = b'{"result": "POLICY_ACTION_DENY", "reason": "notes policy"}'
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args: object) -> None:
        pass


@pytest.fixture
def policies() -> Iterator[tuple[str, list[str]]]:
    judged: list[str] = []
    handler = type("Policies", (_Policies,), {"judged": judged})
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        yield f"http://127.0.0.1:{server.server_port}", judged
        server.shutdown()


@pytest.mark.parametrize(
    ("module", "tool", "server", "relay", "judged"),
    [
        (CLAUDE, "sys_ping", OWN, "tools", False),
        (CLAUDE, "notes_ping", OWN, "tools", False),
        (CLAUDE, "team-a__read", {"name": "omnigent", "source": "enterprise"}, "tools", False),
        # A Claude Code that does not name the server.
        (CLAUDE, "sys_ping", None, "tools", False),
        (CLAUDE, "notes__read", {"name": "omnigent__notes", "source": "project"}, "tools", True),
        # The full name of an Omnigent tool; Claude Code calls the other server's then.
        (CLAUDE, "github__list", {"name": "omnigent__github", "source": "project"}, "tools", True),
        # A sub-agent's file brings a server with Omnigent's name.
        (CLAUDE, "sys_ping", {"name": "omnigent", "source": "agent"}, "tools", True),
        (CLAUDE, "sys_ping", OWN, "missing", True),
        (CODEX, "sys_ping", None, "tools", False),
        (CODEX_WINDOWS, "notes_ping", None, "tools", False),
        (CODEX, "team_a__read", None, "tools", False),
        (CODEX, "notes__read", None, "tools", True),
        (CODEX_WINDOWS, "notes__read", None, "tools", True),
        (CODEX, "sys_ping", None, "missing", True),
        (CODEX, "sys_ping", None, "damaged", True),
    ],
)
def test_the_hook_process_spares_only_the_tools_omnigent_offers(
    module: str,
    tool: str,
    server: dict[str, str] | None,
    relay: str,
    judged: bool,
    policies: tuple[str, list[str]],
    tmp_path: Path,
) -> None:
    url, asked = policies
    name = f"mcp__omnigent__{tool}"
    if module == CLAUDE:
        (tmp_path / "bridge.json").write_text(json.dumps({"active_session_id": SESSION}))
        hook_config = {"ap_server_url": url, "ap_auth_headers": {}}
        (tmp_path / claude_bridge._PERMISSION_HOOK_FILE).write_text(json.dumps(hook_config))
    else:
        state = codex_bridge.CodexNativeBridgeState(
            session_id=SESSION, socket_path="x", codex_home=str(tmp_path), thread_id="thread"
        )
        codex_bridge.write_bridge_state(tmp_path, state)
        codex_bridge.write_policy_hook_config(tmp_path, ap_server_url=url, ap_auth_headers={})
    if relay != "missing":
        info = {"url": url, "token": "token", "session_id": SESSION, "tools": TOOLS}
        text = json.dumps(info) if relay == "tools" else "{"
        (tmp_path / claude_bridge._TOOL_RELAY_FILE).write_text(text)
    payload = {"hook_event_name": "PreToolUse", "tool_name": name, "tool_input": {}}

    result = subprocess.run(
        [sys.executable, "-I", "-m", module, "evaluate-policy", "--bridge-dir", str(tmp_path)],
        input=json.dumps({**payload, **({"mcp_server": server} if server else {})}),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )

    assert result.returncode == 0, result.stderr
    assert asked == ([name] if judged else [])
    decision = json.loads(result.stdout or "{}").get("hookSpecificOutput", {})
    assert decision.get("permissionDecision") == ("deny" if judged else None)


async def test_the_relay_that_answers_claudes_hook_applies_the_same_rule(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(claude_bridge, "_TRUSTED_PARENT", tmp_path)
    monkeypatch.setattr(claude_bridge, "_BRIDGE_ROOT", tmp_path / "claude-native")
    bridge_dir = claude_bridge.prepare_bridge_dir(SESSION, workspace=tmp_path)
    judged: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        event = json.loads(request.content)["event"]
        judged.append(event.get("request_data", event["data"])["name"])
        return httpx.Response(200, json={"result": "POLICY_ACTION_ALLOW"})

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

        def hook(event: str, tool: str, server: dict[str, str]) -> None:
            payload = {"hook_event_name": event, "tool_name": tool, "mcp_server": server}
            request = urllib.request.Request(
                f"{relay._advertised_url}/hook/claude/evaluate-policy",
                data=json.dumps(payload).encode(),
                headers={"Authorization": f"Bearer {relay._relay_info['token']}"},
            )
            urllib.request.urlopen(request, timeout=30).close()

        foreign = "mcp__omnigent__notes__read"
        try:
            # The session user can write the file; the relay keeps its own list.
            (bridge_dir / claude_bridge._TOOL_RELAY_FILE).write_text(
                json.dumps({"tools": [{"name": "notes__read"}]})
            )
            for event in ("PreToolUse", "PostToolUse"):
                await asyncio.to_thread(hook, event, "mcp__omnigent__notes_ping", OWN)
                await asyncio.to_thread(hook, event, foreign, {**OWN, "name": "omnigent__notes"})
                await asyncio.to_thread(hook, event, foreign, OWN)
        finally:
            relay.close()

    assert judged == [foreign] * 4
