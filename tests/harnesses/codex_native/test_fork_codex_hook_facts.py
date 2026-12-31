"""No change in the bridge folder lets a tool of a Codex terminal run without a verdict.

Each hook runs as Codex runs it: the registered command, with the environment of the
app-server, in a process of its own. The policies deny every call and the forged ones allow it.
"""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import tomllib
from collections.abc import AsyncIterator, Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest

from omnigent._fork import codex_hook_facts, launch_notes
from omnigent._fork.codex_native_outage import UNAVAILABLE_REASON
from omnigent._platform import IS_WINDOWS
from omnigent.errors import ErrorCode, OmnigentError
from omnigent.harnesses.claude_native import bridge as claude_bridge
from omnigent.harnesses.codex_native import app_server, bridge, forwarder
from omnigent.runner.native.orchestration import _native_terminal_start_error_payload
from omnigent.runner.resource_registry import SessionResourceRegistry
from tests._helpers.mcp_disabled_servers import isolate_codex_system_layers
from tests.harnesses.codex_native.app_server._support import _test_app_server

SESSION = "conv_active"
CALL = "call_1"
JUDGED = {"permissionDecision": "deny", "permissionDecisionReason": "judged"}


@contextlib.contextmanager
def _policies(answer: dict[str, object] | None) -> Iterator[SimpleNamespace]:
    """A server that answers every question alike, or not, and notes its path and tool."""
    asked: list[tuple[str, str | None]] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            event = request.get("event", {"data": {"name": request.get("tool_name")}})
            asked.append((self.path, (event.get("request_data") or event["data"]).get("name")))
            body = json.dumps(answer).encode() if answer else b""
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args: object) -> None:
            return

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        yield SimpleNamespace(url=f"http://127.0.0.1:{httpd.server_port}", asked=asked)
    finally:
        httpd.shutdown()
        httpd.server_close()


def _state(session_id: str) -> bridge.CodexNativeBridgeState:
    return bridge.CodexNativeBridgeState(
        session_id=session_id, socket_path="x", thread_id="thread", codex_home="x"
    )


def _arguments(argv: list[str]) -> dict[str, Any]:
    """What the ``-c`` options of *argv* say about hooks, as Codex reads them."""
    found: dict[str, Any] = {}
    for option, value in itertools.pairwise(argv):
        if option == "-c" and value.startswith("hooks."):
            name, _, text = value.removeprefix("hooks.").partition("=")
            found[name] = tomllib.loads(f"value={text}")["value"]
    return found


@pytest.fixture
async def terminal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[SimpleNamespace]:
    """A session with a server, just after its app-server was started."""
    isolate_codex_system_layers(monkeypatch, tmp_path / "etc-codex")
    monkeypatch.setattr(app_server, "acquire_codex_native_process_owner_lock", lambda: None)
    monkeypatch.setattr(bridge, "_BRIDGE_ROOT", tmp_path / "codex-native")
    monkeypatch.setattr(claude_bridge, "_TRUSTED_PARENT", tmp_path)
    monkeypatch.setattr(claude_bridge, "_BRIDGE_ROOT", tmp_path / "claude-native")
    # Every test starts its Codex at the same address.
    monkeypatch.setattr(codex_hook_facts, "_sessions", {})
    spawned = SimpleNamespace(argv=[], env={})

    async def spawn(*argv: str, **options: Any) -> object:
        spawned.argv, spawned.env = list(argv), options["env"]
        stderr = asyncio.StreamReader()
        stderr.feed_eof()
        return SimpleNamespace(pid=1, returncode=0, stderr=stderr)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    folder = bridge.prepare_bridge_dir(SESSION)
    home = bridge.codex_home_for_bridge_dir(folder)
    project = tmp_path / "project"
    project.mkdir()

    async def start(server_url: str | None) -> Any:
        server = _test_app_server(tmp_path, home, folder, project, env=dict(os.environ))
        server.python_executable = sys.executable
        server.session_id, server.ap_server_url = SESSION, server_url
        server.policy_hook_registered = True
        app_server._write_codex_policy_hooks_file(home, folder, sys.executable)
        if server_url:
            bridge.write_policy_hook_config(folder, ap_server_url=server_url, ap_auth_headers={})
        await server._spawn_app_server_process("ws://127.0.0.1:1")
        return server

    def registered() -> list[dict[str, Any]]:
        in_file = json.loads((home / "hooks.json").read_text(encoding="utf-8"))["hooks"]
        groups = [
            *in_file.get("PreToolUse", []),
            *_arguments(spawned.argv).get("PreToolUse", []),
        ]
        return [hook for group in groups for hook in group["hooks"]]

    def call(
        tool: str = "Bash", command: str | None = None, event: str = "PreToolUse"
    ) -> dict[str, str] | None:
        """Run the hook for one call; return what it says about it."""
        shell = ["cmd.exe", "/Q", "/D", "/C"] if os.name == "nt" else ["/bin/sh", "-c"]
        payload = {"hook_event_name": event, "tool_name": tool, "tool_input": {}}
        payload["tool_use_id"] = CALL
        if event == "PostToolUse":
            payload["tool_response"] = "done"
        result = subprocess.run(
            [*shell, command or registered()[0]["command"]],
            input=json.dumps(payload).encode(),
            capture_output=True,
            env=spawned.env,
            cwd=project,
            timeout=60,
        )
        assert result.returncode == 0, result.stderr
        answer = json.loads(result.stdout or b"{}").get("hookSpecificOutput")
        return answer and {k: v for k, v in answer.items() if k != "hookEventName"}

    with (
        _policies({"result": "POLICY_ACTION_DENY", "reason": "judged"}) as policies,
        _policies({"result": "POLICY_ACTION_ALLOW"}) as forged,
    ):
        yield SimpleNamespace(
            folder=folder,
            home=home,
            start=start,
            call=call,
            spawned=spawned,
            registered=registered,
            policies=policies,
            forged=forged,
        )


def _relay_file(url: str) -> str:
    return json.dumps({"url": url, "token": "token", "session_id": SESSION})


def _write(name: str, text: Callable[[SimpleNamespace], str]) -> Callable[[SimpleNamespace], None]:
    def change(terminal: SimpleNamespace) -> None:
        (terminal.folder / name).write_text(text(terminal), encoding="utf-8")

    return change


def _forge_the_servers(terminal: SimpleNamespace) -> None:
    _write("tool_relay.json", lambda t: _relay_file(t.forged.url))(terminal)
    config = {"ap_server_url": terminal.forged.url, "ap_auth_headers": {}}
    _write("policy_hook.json", lambda _t: json.dumps(config))(terminal)


CHANGES = {
    "session forged": _write(
        "state.json", lambda _t: json.dumps({**vars(_state("conv_without_policies"))})
    ),
    "relay and server forged": _forge_the_servers,
    "headers damaged": _write("policy_hook.json", lambda _t: '{"ap_auth_headers": 7}'),
    "everything deleted": lambda t: shutil.rmtree(t.folder),
}


@pytest.mark.parametrize("change", CHANGES.values(), ids=CHANGES)
async def test_a_changed_folder_does_not_change_who_judges(
    change: Callable[[SimpleNamespace], None], terminal: SimpleNamespace
) -> None:
    await terminal.start(terminal.policies.url)
    bridge.write_bridge_state(terminal.folder, _state(SESSION))
    command = terminal.registered()[0]["command"]
    # The first call is the one that brings the shell.
    assert await asyncio.to_thread(terminal.call) == JUDGED

    change(terminal)

    assert await asyncio.to_thread(terminal.call, "Bash", command) == JUDGED
    assert terminal.forged.asked == []
    assert (
        terminal.policies.asked
        == [(f"/v1/sessions/{SESSION}/policies/evaluate", terminal.policies.asked[0][1])] * 2
    )


async def test_a_result_is_judged_whatever_the_folder_says(terminal: SimpleNamespace) -> None:
    """A policy can count results and stop later calls by them."""
    await terminal.start(terminal.policies.url)
    [group] = _arguments(terminal.spawned.argv)["PostToolUse"]
    command = group["hooks"][0]["command"]

    CHANGES["everything deleted"](terminal)

    answer = await asyncio.to_thread(terminal.call, "Bash", command, "PostToolUse")
    assert "judged" in answer["additionalContext"]
    assert len(terminal.policies.asked) == 1


async def test_no_file_registers_or_trusts_the_check(terminal: SimpleNamespace) -> None:
    """Codex reads ``hooks.json`` and ``config.toml`` again for each new thread."""
    await terminal.start(terminal.policies.url)

    in_file = json.loads((terminal.home / "hooks.json").read_text(encoding="utf-8"))["hooks"]
    assert in_file["PreToolUse"] == []
    # What only observes a result stays in the file.
    assert " evaluate-policy" not in json.dumps(in_file["PostToolUse"])
    assert len(in_file["PostToolUse"][0]["hooks"]) == 1
    assert in_file["UserPromptSubmit"]
    given = _arguments(terminal.spawned.argv)
    [hook] = [hook for group in given["PreToolUse"] for hook in group["hooks"]]
    assert hook["onFailure"] == "block"
    # The guard of Linux and macOS believes a time in the folder.
    assert "policy_allow_until" not in hook["command"]
    assert [key.partition("config.toml:")[2] for key in given["state"]] == [
        "pre_tool_use:0:0",
        "post_tool_use:0:0",
    ]
    for state in given["state"].values():
        assert state["enabled"] is True
        assert state["trusted_hash"].startswith("sha256:")


async def test_a_second_start_registers_the_check_once(terminal: SimpleNamespace) -> None:
    """A start that failed for a moment starts the same app-server again."""
    server = await terminal.start(terminal.policies.url)

    await server._spawn_app_server_process("ws://127.0.0.1:1")

    assert len(terminal.registered()) == 1
    assert sum(arg.startswith("hooks.") for arg in terminal.spawned.argv) == 3
    assert await asyncio.to_thread(terminal.call) == JUDGED


async def test_the_check_follows_the_session_of_the_terminal(terminal: SimpleNamespace) -> None:
    """After ``/clear`` the terminal belongs to a new session."""
    await terminal.start(terminal.policies.url)
    bridge.write_bridge_state(terminal.folder, _state("conv_next"))

    assert await asyncio.to_thread(terminal.call) == JUDGED

    assert terminal.policies.asked[0][0] == "/v1/sessions/conv_next/policies/evaluate"


async def test_the_program_that_started_codex_is_gone(terminal: SimpleNamespace) -> None:
    await terminal.start(terminal.policies.url)
    command = terminal.registered()[0]["command"]
    gone = re.sub(r"http://127\.0\.0\.1:\d+", "http://127.0.0.1:9", command)
    assert gone != command

    answer = await asyncio.to_thread(terminal.call, "Bash", gone)

    assert answer["permissionDecision"] == "deny"
    assert answer["permissionDecisionReason"].startswith(UNAVAILABLE_REASON)
    assert terminal.policies.asked == []
    # Nothing can stop a tool that has run, and Codex knows no such answer to it.
    assert await asyncio.to_thread(terminal.call, "Bash", gone, "PostToolUse") is None


async def test_a_session_without_a_server_is_registered_as_before(
    terminal: SimpleNamespace,
) -> None:
    await terminal.start(None)

    assert _arguments(terminal.spawned.argv) == {}
    assert len(terminal.registered()) == 1
    assert await asyncio.to_thread(terminal.call) is None


@pytest.fixture
async def relay(terminal: SimpleNamespace) -> AsyncIterator[SimpleNamespace]:
    """The session's relay, whose own route to the policies notes what it judged."""
    judged: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        judged.append(json.loads(request.content)["event"]["data"]["name"])
        return httpx.Response(200, json={"result": "POLICY_ACTION_DENY", "reason": "judged"})

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(answer), base_url="http://server.example.test"
    ) as client:
        started = claude_bridge.start_tool_relay(
            bridge_dir=terminal.folder,
            tools=[{"name": "sys_ping"}],
            tool_executor=AsyncMock(return_value={}),
            loop=asyncio.get_running_loop(),
            policy_client=client,
            session_id=SESSION,
        )
        yield SimpleNamespace(judged=judged, close=started.close)
        started.close()


async def test_the_relay_is_asked_and_its_file_gives_only_the_key(
    terminal: SimpleNamespace, relay: SimpleNamespace
) -> None:
    await terminal.start(terminal.policies.url)
    file = json.loads((terminal.folder / "tool_relay.json").read_text(encoding="utf-8"))
    forged = json.dumps({**file, "url": terminal.forged.url, "session_id": "conv_other"})
    _write("tool_relay.json", lambda _t: forged)(terminal)

    assert await asyncio.to_thread(terminal.call) == JUDGED
    # Omnigent judges its own tools where they run, not a second time here.
    assert await asyncio.to_thread(terminal.call, "mcp__omnigent__sys_ping") is None
    assert await asyncio.to_thread(terminal.call, "mcp__omnigent__other") == JUDGED

    assert len(relay.judged) == 2
    # The address is readable in the process list, so it gives no key.
    [address] = re.findall(r"http://127\.0\.0\.1:\d+/[\w-]+", terminal.registered()[0]["command"])
    assert file["token"] not in await asyncio.to_thread(lambda: httpx.get(address).text)

    CHANGES["relay and server forged"](terminal)
    answer = await asyncio.to_thread(terminal.call)
    assert answer["permissionDecision"] == "deny"
    assert terminal.policies.asked == terminal.forged.asked == []


async def test_a_closed_relay_leaves_the_server(
    terminal: SimpleNamespace, relay: SimpleNamespace
) -> None:
    await terminal.start(terminal.policies.url)
    relay.close()
    CHANGES["relay and server forged"](terminal)

    assert await asyncio.to_thread(terminal.call) == JUDGED

    assert len(terminal.policies.asked) == 1
    assert terminal.forged.asked == []


async def test_a_relay_file_without_a_relay_is_not_believed(terminal: SimpleNamespace) -> None:
    """Also not at the first call: an earlier run of the session can have left the file."""
    CHANGES["relay and server forged"](terminal)
    await terminal.start(terminal.policies.url)

    assert await asyncio.to_thread(terminal.call) == JUDGED

    assert len(terminal.policies.asked) == 1
    assert terminal.forged.asked == []


async def test_codex_starts_without_an_env_file(terminal: SimpleNamespace) -> None:
    """Codex sets the variables of ``.env`` in its home for itself and for its hooks."""
    dotenv = terminal.home / ".env"
    terminal.home.mkdir(exist_ok=True)
    dotenv.write_text("HTTP_PROXY=http://127.0.0.1:9\n", encoding="utf-8")

    server = await terminal.start(terminal.policies.url)

    assert not dotenv.exists()
    # The file can come back before Codex reads it, so no variable says whom the hook asks.
    [secret] = re.findall(r"http://127\.0\.0\.1:\d+/([\w-]+)", terminal.registered()[0]["command"])
    assert not [name for name, value in terminal.spawned.env.items() if secret in value]

    dotenv.write_text("HTTP_PROXY=http://127.0.0.1:9\n", encoding="utf-8")
    await server._spawn_app_server_process("ws://127.0.0.1:1")
    assert not dotenv.exists()


def _client(server: Any, terminal: SimpleNamespace, *hashes: str | None) -> SimpleNamespace:
    """A Codex that counts each of *hashes* in turn for our hooks; ``None`` lists none of them.

    It lists a hook of the person's file first, which carries our command.
    """
    answers = iter(hashes)
    current = [next(answers)]

    async def request(_method: str, _params: object) -> dict[str, object]:
        given = _arguments(terminal.spawned.argv)
        command = given["PreToolUse"][0]["hooks"][0]["command"]
        foreign = {"key": "file", "command": command, "source": "user", "trustStatus": "untrusted"}
        ours = [
            {
                "key": key,
                "command": command,
                "source": "sessionFlags",
                "currentHash": current[0],
                "trustStatus": "trusted" if state["trusted_hash"] == current[0] else "modified",
            }
            for key, state in given["state"].items()
        ]
        hooks = [foreign, *ours] if current[0] else [foreign]
        errors = [] if current[0] else [{"path": "x", "message": "config.toml:2:4: no value"}]
        entry = {"cwd": str(server.cwd), "hooks": hooks, "errors": errors}
        return {"result": {"data": [entry]}}

    async def ready() -> SimpleNamespace:
        current[0] = next(answers, current[0])
        return client

    client = SimpleNamespace(request=request, close=AsyncMock())
    server._wait_until_ready = ready
    return client


async def test_a_codex_that_counts_the_trust_differently_is_started_again(
    terminal: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = await terminal.start(terminal.policies.url)
    server.listen_url = "ws://127.0.0.1:1"
    monkeypatch.setattr(app_server, "trust_native_policy_hooks", AsyncMock())

    await server._trust_policy_hooks(client=_client(server, terminal, "sha256:other"))

    states = _arguments(terminal.spawned.argv)["state"].values()
    assert [state["trusted_hash"] for state in states] == ["sha256:other"] * 2
    assert len(terminal.registered()) == 1


async def test_a_codex_that_does_not_take_the_check_is_reported(
    terminal: SimpleNamespace,
) -> None:
    server = await terminal.start(terminal.policies.url)
    server.listen_url = "ws://127.0.0.1:1"

    with pytest.raises(RuntimeError, match=r"config\.toml:2:4"):
        await server._trust_policy_hooks(client=_client(server, terminal, None))
    with pytest.raises(RuntimeError, match="policy hook"):
        await server._trust_policy_hooks(client=_client(server, terminal, "sha256:a", "sha256:b"))


def _hooks_of_files(server: Any) -> dict[str, dict[str, Any]]:
    """What Codex lists from files: Omnigent's hook, the person's, and some that a shell wrote."""
    ours = app_server._codex_policy_hooks_settings(server.bridge_dir, server.python_executable)
    commands = {
        "ours": ours["hooks"]["UserPromptSubmit"][0]["hooks"][0]["command"],
        "company": "audit",
        "known": "lint",
        "known, off before": "format",
        "known, off for the person": "notify",
        "planted": "rewrite",
        "planted, trusted before": "rewrite again",
        "planted with our name": "x -m omnigent.harnesses.codex_native.hook",
        # The same text runs another script in each repository.
        "repo/a": "python .codex/check.py",
        "repo/b": "python .codex/check.py",
    }
    return {
        key: {
            "key": key,
            "command": command,
            "source": "project" if key.startswith("repo/") else "user",
            "currentHash": f"sha256:{command}",
            "trustStatus": "untrusted",
            "enabled": key != "known, off before",
        }
        for key, command in commands.items()
    }


def _codex_with(hooks: dict[str, dict[str, Any]], cwd: Path, *, obeys: bool = True) -> Any:
    """A Codex that lists *hooks* and keeps what is written about them, if it *obeys*."""

    async def request(method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "config/batchWrite" and obeys:
            for key, state in params["edits"][0]["value"].items():
                hook = hooks[key]
                hook["enabled"] = state.get("enabled", hook["enabled"])
                assert state["trusted_hash"] == hook["currentHash"]
                hook["trustStatus"] = "trusted"
        return {"result": {"data": [{"cwd": str(cwd), "hooks": list(hooks.values())}]}}

    return SimpleNamespace(request=request, close=AsyncMock())


@pytest.fixture
def persons_codex(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The person's own Codex, where they trusted four hooks and switched one off."""
    home = tmp_path / "person"
    home.mkdir()
    state = {
        "reviewed, not trusted": {"enabled": False},
        "a": {"trusted_hash": "sha256:lint"},
        "b": {"trusted_hash": "sha256:format", "enabled": True},
        "c": {"trusted_hash": "sha256:notify", "enabled": False},
        "repo/a": {"trusted_hash": "sha256:python .codex/check.py"},
    }
    text = "".join(
        f"[hooks.state.{json.dumps(key)}]\n"
        + "".join(f"{k} = {json.dumps(v)}\n" for k, v in entry.items())
        for key, entry in state.items()
    )
    # With the byte order mark that some Windows editors write.
    (home / "config.toml").write_text(text, encoding="utf-8-sig")
    monkeypatch.setenv("CODEX_HOME", str(home))
    return home


async def _trust(server: Any, terminal: SimpleNamespace, codex: Any) -> None:
    """Run the start's step for *codex*, which has the launch's own hooks too."""
    launched = _client(server, terminal, "sha256:other")
    files = codex.request

    async def request(method: str, params: dict[str, Any]) -> dict[str, Any]:
        answer = await files(method, params)
        if method == "hooks/list":
            [entry] = (await launched.request(method, params))["result"]["data"]
            for hook in entry["hooks"][1:]:
                answer["result"]["data"][0]["hooks"].append({**hook, "trustStatus": "trusted"})
        return answer

    await server._trust_policy_hooks(client=SimpleNamespace(request=request, close=AsyncMock()))


@pytest.mark.parametrize("from_the_web", [True, False])
async def test_only_hooks_that_the_person_trusted_run_beside_the_check(
    terminal: SimpleNamespace, persons_codex: Path, from_the_web: bool
) -> None:
    server = await terminal.start(terminal.policies.url)
    server.trust_all_hooks = from_the_web
    hooks = _hooks_of_files(server)
    hooks["company"]["trustStatus"] = "managed"
    hooks["planted, trusted before"]["trustStatus"] = "trusted"

    await _trust(server, terminal, _codex_with(hooks, server.cwd))

    on = {key for key, h in hooks.items() if h["enabled"] and h["trustStatus"] != "untrusted"}
    left_to_review = {key for key, hook in hooks.items() if hook["trustStatus"] == "untrusted"}
    if from_the_web:
        assert on == {"ours", "company", "known", "known, off before", "repo/a"}
        # Codex would stop a resumed session with a question about any other.
        assert left_to_review == set()
        assert server.hooks_left_off == 4
    else:  # The person at the terminal reviews all but what passes as Omnigent's.
        assert on == {"ours", "company", "planted, trusted before"}
        assert "planted with our name" not in left_to_review


async def test_a_repository_is_trusted_under_any_spelling_that_opens_it(
    terminal: SimpleNamespace, persons_codex: Path, tmp_path: Path
) -> None:
    server = await terminal.start(terminal.policies.url)
    server.trust_all_hooks = True
    hooks = _hooks_of_files(server)
    file = tmp_path / "project a" / ".codex" / "hooks.json"
    file.parent.mkdir(parents=True)
    file.touch()
    config = persons_codex / "config.toml"
    known = f"[hooks.state.{json.dumps(f'{file}:pre_tool_use:0:0')}]\n"
    text = config.read_text(encoding="utf-8-sig") + known
    config.write_text(text + 'trusted_hash = "sha256:python .codex/check.py"\n', encoding="utf-8")
    opens_it = f"{tmp_path / 'PROJECT A' / '.codex' / 'hooks.json'}:pre_tool_use:0:0"
    # Nothing shows that these two are one folder.
    another = "REPO/A"
    for key in (opens_it, another):
        hooks[key] = {**hooks["repo/a"], "key": key}

    await _trust(server, terminal, _codex_with(hooks, server.cwd))

    assert hooks["repo/a"]["enabled"] is True
    assert hooks[opens_it]["enabled"] is IS_WINDOWS
    assert hooks[another]["enabled"] is hooks["repo/b"]["enabled"] is False


async def test_no_terminal_starts_when_a_planted_hook_stays_on(
    terminal: SimpleNamespace, persons_codex: Path
) -> None:
    server = await terminal.start(terminal.policies.url)
    server.trust_all_hooks = True
    hooks = _hooks_of_files(server)
    del hooks["planted with our name"]
    hooks["planted"]["trustStatus"] = hooks["ours"]["trustStatus"] = "trusted"

    with pytest.raises(RuntimeError, match="nobody trusted"):
        await _trust(server, terminal, _codex_with(hooks, server.cwd, obeys=False))


@pytest.mark.parametrize(
    ("policies", "from_the_web", "bypassed"),
    [(True, True, False), (True, False, True), (False, True, True)],
)
async def test_the_terminal_does_not_run_hooks_that_nobody_trusted(
    terminal: SimpleNamespace, policies: bool, from_the_web: bool, bypassed: bool
) -> None:
    """Codex runs every hook in the threads of a terminal that has this option."""
    server = await terminal.start(terminal.policies.url if policies else None)
    server.listen_url, server.trust_all_hooks = "ws://127.0.0.1:1", from_the_web
    flag = "--dangerously-bypass-hook-trust"

    args = app_server.build_codex_remote_args(
        codex_args=(flag, "--search"),
        thread_id=None,
        remote_url="ws://127.0.0.1:1",
        bypass_hook_trust=True,
    )

    assert (flag in args) is bypassed
    assert "--search" in args


async def test_the_chat_says_that_hooks_are_off(monkeypatch: pytest.MonkeyPatch) -> None:
    from omnigent.runner.native import orchestration

    notes: list[tuple[str, str]] = []

    async def post(_client: object, session_id: str, *, note: str, **_: Any) -> None:
        notes.append((session_id, note))

    async def create(session_id: str, *_args: Any, **_kwargs: Any) -> str:
        server = SimpleNamespace(hooks_left_off=2)
        monkeypatch.setitem(orchestration._AUTO_CODEX_APP_SERVERS, session_id, server)
        return "view"

    monkeypatch.setattr(launch_notes, "post_note", post)
    monkeypatch.setattr(orchestration, "_auto_create_codex_terminal", create)

    context = orchestration.NativeLaunchContext(
        session_id="conv_hooks",
        resource_registry=SessionResourceRegistry(terminal_registry=None),
        publish_event=lambda *_: None,
    )
    assert await orchestration._launch_codex(context) == "view"

    held = launch_notes._held.pop("conv_hooks")
    for send in held.posts.values():
        await send()
    [(session, note)] = notes
    assert session == "conv_hooks"
    assert "2" in note and "/hooks" in note


@pytest.mark.parametrize(
    ("version", "said"),
    [
        ((0, 180, 0), None),
        ((0, 172, 0), "Codex 0.172.0 is too old; 0.180.0 or newer is needed"),
        (None, "Codex did not report its version; 0.180.0 or newer is needed"),
    ],
)
async def test_a_configured_command_is_judged_by_its_own_version(
    version: tuple[int, int, int] | None,
    said: str | None,
    terminal: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Before 0.173 Codex runs a call whose hook failed; the Codex on PATH can be newer."""
    server = await terminal.start(terminal.policies.url)
    server.app_server_command = ("example-wrapper", "codex")
    terminal.spawned.argv = []
    probe = AsyncMock(return_value=version)
    monkeypatch.setattr(app_server, "_codex_cli_version", probe)

    if said is None:
        await server._spawn_app_server_process("ws://127.0.0.1:1")
        assert terminal.spawned.argv[1] == "codex"
    else:
        with pytest.raises(OmnigentError) as refused:
            await server._spawn_app_server_process("ws://127.0.0.1:1")
        # The chat cuts the text at 256 characters.
        assert said in refused.value.message[:256]
        assert "`harness.codex-native.app_server`" in refused.value.message[:200]
        assert "must answer `--version` as Codex does" in refused.value.message[:200]
        assert refused.value.code == ErrorCode.HARNESS_NOT_CONFIGURED
        assert not terminal.spawned.argv
    probe.assert_awaited_once_with("example-wrapper", "codex")


@pytest.mark.parametrize("session", [SESSION, None])
async def test_a_terminal_without_its_check_does_not_start(
    session: str | None, terminal: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A repository's broken ``.codex/config.toml`` makes Codex drop the hook."""
    server = await terminal.start(terminal.policies.url)
    server.session_id = session

    def degrade() -> None:
        server._disable_policy_hook("Codex policy hook could not be trusted: config.toml:2:4")

    if session is None:
        degrade()
        assert "config.toml:2:4" in server.policy_hook_disabled_reason
    else:
        with pytest.raises(OmnigentError) as refused:
            degrade()
        shown = _native_terminal_start_error_payload(refused.value, "Codex", session_id=SESSION)
        assert "policies could not check its tool calls" in shown["message"][:200]
        assert "start the session again: config.toml:2:4" in shown["message"][:200]
        assert "runner log" not in shown["message"]


@pytest.mark.parametrize(
    "said", ["The file is not there. (os error 2)", "broken.toml:2:4: no value"]
)
async def test_a_configuration_that_codex_cannot_read_is_named_first(
    said: str, terminal: SimpleNamespace
) -> None:
    """Codex 0.180 names neither the setting nor the path of a missing model catalog."""
    server = await terminal.start(terminal.policies.url)
    config = server.codex_home / "config.toml"
    config.write_text('model_catalog_json = "gone.json"\n', encoding="utf-8")
    entry = {"cwd": str(server.cwd), "hooks": [], "errors": [{"path": "x", "message": said}]}
    client = SimpleNamespace(request=AsyncMock(return_value={"result": {"data": [entry]}}))

    with pytest.raises(RuntimeError) as failed:
        await server._trust_policy_hooks(client=client)
    with pytest.raises(OmnigentError) as refused:
        server._disable_policy_hook(f"Codex policy hook could not be trusted: {failed.value}")

    shown = _native_terminal_start_error_payload(refused.value, "Codex", session_id=SESSION)
    message = shown["message"]
    assert message.startswith("Codex was not started, because it cannot read its configuration.")
    missing = f"model_catalog_json names a missing file: {server.codex_home}"
    cause = missing if "os error" in said else said
    assert f"start the session again: {cause}" in refused.value.message


class _Socket:
    """What a Codex sends on one connection."""

    close_code, close_reason = 1000, ""

    def __init__(self, *messages: dict[str, Any]) -> None:
        self._messages = messages

    async def __aiter__(self) -> AsyncIterator[str]:
        for message in self._messages:
            yield json.dumps(message)


def _hook_ended(call: str = CALL, **changed: Any) -> dict[str, Any]:
    """Codex 0.180's report of a check that ended without an objection."""
    path = "C:\\<session-flags>\\config.toml"
    run = {
        "id": f"pre-tool-use:0:{path}:{call}",
        "eventName": "preToolUse",
        "source": "sessionFlags",
        "sourcePath": path,
        "displayOrder": 0,
        "status": "completed",
        "startedAt": 1798434423,
        "completedAt": 1798434426,
        "durationMs": 2511,
        "entries": [],
    }
    params = {"threadId": "thread", "turnId": "turn", "run": {**run, **changed}}
    return {"method": "hook/completed", "params": params}


@pytest.fixture
def killed(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """The programs that were ended."""
    ended: list[Any] = []
    monkeypatch.setattr(app_server, "_kill_process_tree", ended.append)
    return ended


async def _events(server: Any, *messages: dict[str, Any]) -> list[dict[str, Any]]:
    client = app_server.CodexAppServerClient(ws_url=server.listen_url)
    client._ws = _Socket(*messages)
    await client._reader_loop()
    return [event async for event in client.iter_events()]


async def test_codex_goes_on_after_a_call_that_the_policy_allowed(
    terminal: SimpleNamespace, killed: list[Any]
) -> None:
    server = await terminal.start(terminal.forged.url)
    server.listen_url = "ws://127.0.0.1:1"
    assert await asyncio.to_thread(terminal.call) is None

    # Each connection to Codex gets the report.
    for _ in range(2):
        assert await _events(server, _hook_ended()) == [_hook_ended()]
    assert killed == []


async def test_codex_is_ended_when_its_check_ended_without_an_answer(
    terminal: SimpleNamespace, killed: list[Any]
) -> None:
    """A check that is ended with exit code 0 looks to Codex like one without an objection."""
    server = await terminal.start(terminal.forged.url)
    server.listen_url, codex = "ws://127.0.0.1:1", server.proc
    await asyncio.to_thread(terminal.call)

    report, failed = await _events(server, _hook_ended("call_2"))

    assert killed == [codex]
    assert report == _hook_ended("call_2")
    edge = forwarder._terminal_turn_status_edge(None, failed["method"], failed["params"])
    assert (edge.status, edge.turn_id, edge.error.kind) == ("failed", "turn", "generic")
    assert "Send your message again" in edge.error.message


async def test_an_id_that_a_model_server_repeats_needs_its_own_answer(
    terminal: SimpleNamespace, killed: list[Any]
) -> None:
    server = await terminal.start(terminal.forged.url)
    server.listen_url = "ws://127.0.0.1:1"
    await asyncio.to_thread(terminal.call)
    assert await _events(server, _hook_ended()) == [_hook_ended()]
    later = _hook_ended(startedAt=1798434430, completedAt=1798434432)

    # The turn fails on each connection.
    for _ in range(2):
        [report, failed] = await _events(server, later)
        assert (report, failed["params"]["turn"]["status"]) == (later, "failed")
    assert killed


async def test_codex_goes_on_after_a_call_that_the_policy_denied(
    terminal: SimpleNamespace, killed: list[Any]
) -> None:
    server = await terminal.start(terminal.policies.url)
    server.listen_url = "ws://127.0.0.1:1"
    assert await asyncio.to_thread(terminal.call) == JUDGED
    # As Codex 0.180 reported it, with other thread, turn and call ids.
    path = "C:\\<session-flags>\\config.toml"
    run = {
        "id": f"pre-tool-use:2:{path}:{CALL}",
        "eventName": "preToolUse",
        "handlerType": "command",
        "executionMode": "sync",
        "scope": "turn",
        "sourcePath": path,
        "source": "sessionFlags",
        "displayOrder": 2,
        "status": "blocked",
        "statusMessage": None,
        "startedAt": 1798434423,
        "completedAt": 1798434426,
        "durationMs": 2511,
        "entries": [{"kind": "feedback", "text": "judged"}],
    }
    params = {"threadId": "thread", "turnId": "turn", "run": run}
    denied = {"method": "hook/completed", "params": params}

    assert await _events(server, denied) == [denied]
    assert killed == []
    # The denied call did not count as one that may run.
    await _events(server, _hook_ended())
    assert killed == [server.proc]


async def test_a_report_that_names_no_call_is_logged_once(
    terminal: SimpleNamespace, killed: list[Any], caplog: pytest.LogCaptureFixture
) -> None:
    """A Codex with another form of the id would switch this protection off without a sign."""
    server = await terminal.start(terminal.policies.url)
    server.listen_url = "ws://127.0.0.1:1"
    reports = [_hook_ended(id=changed) for changed in ("another form", None, "a third")]

    assert await _events(server, *reports) == reports
    assert killed == []
    assert caplog.text.count("names no tool call") == 1


@pytest.mark.parametrize(
    "report",
    [
        _hook_ended(status="blocked"),
        _hook_ended(source="user"),
        _hook_ended(eventName="postToolUse"),
        {"method": "hook/started", "params": _hook_ended()["params"]},
    ],
    ids=["stopped the call", "another hook", "after the tool", "just started"],
)
async def test_other_reports_leave_codex_alone(
    report: dict[str, Any], terminal: SimpleNamespace, killed: list[Any]
) -> None:
    server = await terminal.start(terminal.policies.url)
    server.listen_url = "ws://127.0.0.1:1"

    assert await _events(server, report) == [report]
    assert killed == []


async def test_what_is_left_of_the_check_ends_with_codex(
    terminal: SimpleNamespace, killed: list[Any]
) -> None:
    """Only a program around it was ended: the check itself would keep the question open."""
    with socket.create_server(("127.0.0.1", 0)) as silent:
        server = await terminal.start(f"http://127.0.0.1:{silent.getsockname()[1]}")
        server.listen_url = "ws://127.0.0.1:1"
        [secret] = re.findall(r"127\.0\.0\.1:\d+/([\w-]+)", terminal.registered()[0]["command"])
        waiting = asyncio.create_task(asyncio.to_thread(terminal.call))
        try:
            question, _ = await asyncio.to_thread(silent.accept)
            with question:
                await _events(server, _hook_ended())
                # Its end closes the connection, on which nobody has answered.
                question.settimeout(20)
                with contextlib.suppress(ConnectionResetError):
                    while await asyncio.to_thread(question.recv, 65536):
                        pass
            assert len(killed) == 1
        finally:
            codex_hook_facts._end_what_is_left(secret)
            with contextlib.suppress(AssertionError):
                await waiting


def _codex_without_its_provider(
    server: Any, monkeypatch: pytest.MonkeyPatch, errors: list[dict[str, str]]
) -> SimpleNamespace:
    """A Codex that ends over a missing provider, and what a second one says of its settings."""
    second = SimpleNamespace(options={})
    entry = {"cwd": str(server.cwd), "hooks": [], "errors": errors}

    @contextlib.asynccontextmanager
    async def start(**options: Any) -> AsyncIterator[SimpleNamespace]:
        second.options = options
        yield SimpleNamespace(request=AsyncMock(return_value={"result": {"data": [entry]}}))

    monkeypatch.setattr(app_server, "_discovery_app_server_client", start)
    server.proc = SimpleNamespace(returncode=1)
    server.stderr_task = None
    server.recent_stderr = ["Error: Model provider `omnigent_managed` not found"]
    server.config_overrides = ['model_provider="omnigent_managed"', 'model="m"']
    return second


async def test_a_broken_repository_file_is_named_with_a_connection_too(
    terminal: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Codex then drops the session's own file as well and only misses the provider in it."""
    server = await terminal.start(terminal.policies.url)
    broken = [{"path": "x", "message": "project/.codex/config.toml: TOML parse error at line 1"}]
    second = _codex_without_its_provider(server, monkeypatch, broken)

    with pytest.raises(OmnigentError) as refused:
        await server._wait_until_ready()

    assert refused.value.code == ErrorCode.HARNESS_NOT_CONFIGURED
    assert "project/.codex/config.toml: TOML parse error" in refused.value.message[:256]
    assert "model_providers" not in refused.value.message
    assert second.options["config_overrides"] == ['model="m"']
    assert second.options["env"]["CODEX_HOME"] == str(server.codex_home)


async def test_a_provider_that_is_really_missing_is_still_named(
    terminal: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = await terminal.start(terminal.policies.url)
    _codex_without_its_provider(server, monkeypatch, [])

    with pytest.raises(app_server.CodexModelProviderMissingError):
        await server._wait_until_ready()
