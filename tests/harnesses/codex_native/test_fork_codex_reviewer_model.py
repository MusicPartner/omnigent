"""The reviewer of "Approve for me" on a connection whose gateway has only its own model ids."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from omnigent.gateway_models import AUTH_VIRTUAL_KEY
from omnigent.harnesses.codex_native.app_server import CodexNativeAppServer
from omnigent.runner.managed_connection_delivery import (
    CODEX_KEY_ENV,
    DeliveredConnection,
    codex_config_overrides,
)
from tests.harnesses.codex_native.app_server._support import _test_app_server

_MODEL = "openai:gpt-6-luna"
_REVIEWER = "codex-auto-review"
_CATALOG = {
    "models": [
        {"slug": "gpt-6-luna", "auto_review_model_override": "gpt-5.6-luna"},
        {"slug": _REVIEWER, "auto_review_model_override": None},
    ]
}


def _server(tmp_path: Path, *, connection: bool = True) -> Any:
    home, workspace = tmp_path / "private", tmp_path / "workspace"
    home.mkdir()
    workspace.mkdir()
    server = _test_app_server(tmp_path, home, tmp_path / "bridge", workspace)
    server.session_model_reviews = connection
    return server


def _write_catalog(path: Path, catalog: object = _CATALOG) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(catalog), encoding="utf-8")
    return path


def _name_catalog(config: Path, catalog: Path, rest: str = "") -> None:
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(f"model_catalog_json = {json.dumps(str(catalog))}\n{rest}", encoding="utf-8")


def _used_catalog(server: CodexNativeAppServer) -> Any:
    """The catalog the last ``-c`` names; Codex keeps the last of a repeated override."""
    (*_, last) = [o for o in server.config_overrides if o.startswith("model_catalog_json=")]
    path = Path(json.loads(last.partition("=")[2]))
    assert path.parent == server.codex_home
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.mark.parametrize("layer", ["home", "launch", "repository"])
async def test_the_sessions_catalog_names_no_other_reviewer(tmp_path: Path, layer: str) -> None:
    server = _server(tmp_path)
    person = _write_catalog(tmp_path / "person" / "catalog.json")
    other = _write_catalog(tmp_path / "other.json", {"models": [{"slug": "unused"}]})
    config = server.codex_home / "config.toml"
    if layer == "home":
        _name_catalog(config, person)
    elif layer == "launch":
        _name_catalog(config, other)
        server.config_overrides = [f"model_catalog_json={json.dumps(str(person))}"]
    else:
        (server.cwd / ".git").mkdir()
        trust = f"[projects.{json.dumps(str(server.cwd))}]\ntrust_level = 'trusted'\n"
        _name_catalog(config, other, trust)
        _name_catalog(server.cwd / ".codex" / "config.toml", person)
    before = person.read_bytes()

    await server._prepare_launch_model_catalog(_MODEL)

    assert _used_catalog(server) == {
        "models": [{"slug": "gpt-6-luna", "auto_review_model_override": None}]
    }
    assert person.read_bytes() == before


@pytest.mark.parametrize(
    "case", ["own login", "configured launcher", "no catalog", "nothing to change", "unreadable"]
)
async def test_a_launch_that_needs_no_copy_keeps_its_catalog(tmp_path: Path, case: str) -> None:
    server = _server(tmp_path, connection=case != "own login")
    if case == "configured launcher":
        server.app_server_command = ("launcher", "codex")
    person = _write_catalog(
        tmp_path / "catalog.json",
        {"models": [{"slug": "gpt-6-luna"}]} if case == "nothing to change" else _CATALOG,
    )
    if case == "unreadable":
        person.write_text("{", encoding="utf-8")
    if case != "no catalog":
        _name_catalog(server.codex_home / "config.toml", person)

    await server._prepare_launch_model_catalog(_MODEL)

    assert server.config_overrides == []


# --- the real Codex against a stand-in gateway ---------------------------------------


class _Gateway:
    """Answers the Responses API for ids with a provider only, and records who asked for what."""

    def __init__(self, command: str, verdict: str | None) -> None:
        self.command = command
        self.verdict = verdict
        self.turns: list[dict[str, Any]] = []
        self.reviews: list[str] = []

    def answer(self, body: dict[str, Any], *, review: bool) -> dict[str, Any] | None:
        """The output item for one request, or ``None`` to refuse it."""
        if review:
            self.reviews.append(body["model"])
        else:
            self.turns.append(body)
        if not body["model"].startswith("openai:") or (review and self.verdict is None):
            return None
        if not review and len(self.turns) == 1:
            arguments = {
                "cmd": self.command,
                "command": self.command,
                "sandbox_permissions": "require_escalated",
                "justification": "Create the file?",
            }
            names = [tool.get("name") for tool in body["tools"]]
            name = "exec_command" if "exec_command" in names else "shell_command"
            return {
                "type": "function_call",
                "call_id": "call_1",
                "name": name,
                "arguments": json.dumps(arguments),
            }
        text = self.verdict if review else "done"
        content = [{"type": "output_text", "text": text, "annotations": []}]
        return {"type": "message", "id": "msg_1", "role": "assistant", "content": content}


@contextmanager
def _serve(gateway: _Gateway) -> Iterator[str]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args: object) -> None:
            pass

        def do_GET(self) -> None:
            self.send_error(404)

        def do_POST(self) -> None:
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            review = self.headers.get("x-openai-subagent") == "guardian"
            item = gateway.answer(body, review=review)
            if item is None:
                self.send_error(404)
                return
            response = {"id": "resp_1", "output": [item], "status": "completed"}
            response["usage"] = {"input_tokens": 1, "output_tokens": 1, "total_tokens": 2}
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            for event in (
                {"type": "response.created", "response": {"id": "resp_1"}},
                {"type": "response.output_item.done", "output_index": 0, "item": item},
                {"type": "response.completed", "response": response},
            ):
                self.wfile.write(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n".encode())

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/v1"
    finally:
        server.shutdown()
        server.server_close()


def _run_turn(codex: str, server: CodexNativeAppServer, env: dict[str, str]) -> None:
    """Run one "Approve for me" turn in Codex's app-server to its end."""
    overrides = [arg for override in server.config_overrides for arg in ("-c", override)]
    process = subprocess.Popen(
        [codex, *overrides, "app-server"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        cwd=server.cwd,
        env=env,
        text=True,
        encoding="utf-8",
    )
    assert process.stdin is not None and process.stdout is not None
    watchdog = threading.Timer(120, process.kill)
    watchdog.start()

    def send(message: dict[str, Any]) -> None:
        process.stdin.write(json.dumps(message) + "\n")
        process.stdin.flush()

    def until(found: Callable[[dict[str, Any]], bool]) -> dict[str, Any]:
        for line in process.stdout:
            message = json.loads(line)
            assert "error" not in message, message
            # Nobody answers a question here: one put to the person would hang the turn.
            assert not ("id" in message and "method" in message), message
            if found(message):
                return message
        raise AssertionError("Codex ended before the turn did")

    try:
        client = {"name": "test", "version": "1"}
        send({"id": 1, "method": "initialize", "params": {"clientInfo": client}})
        until(lambda message: message.get("id") == 1)
        send({"method": "initialized"})
        thread = {
            "cwd": str(server.cwd),
            "approvalPolicy": "on-request",
            "approvalsReviewer": "auto_review",
            "sandbox": "read-only",
        }
        send({"id": 2, "method": "thread/start", "params": thread})
        thread_id = until(lambda message: message.get("id") == 2)["result"]["thread"]["id"]
        text = [{"type": "text", "text": "Create the file."}]
        send({"id": 3, "method": "turn/start", "params": {"threadId": thread_id, "input": text}})
        until(lambda message: message.get("method") == "turn/completed")
    finally:
        watchdog.cancel()
        process.kill()
        process.wait()


def _verdict(outcome: str) -> str:
    risk = "low" if outcome == "allow" else "high"
    return json.dumps(
        {
            "risk_level": risk,
            "user_authorization": "high" if outcome == "allow" else "low",
            "outcome": outcome,
            "rationale": "test",
        }
    )


@pytest.mark.skipif(shutil.which("codex") is None, reason="requires the Codex CLI")
@pytest.mark.timeout(240)
@pytest.mark.parametrize(
    ("fixed", "verdict", "runs"),
    [
        pytest.param(True, _verdict("allow"), True, id="approved"),
        pytest.param(True, _verdict("deny"), False, id="refused"),
        pytest.param(True, "Looks fine to me.", False, id="unclear"),
        pytest.param(True, None, False, id="unreachable"),
        pytest.param(False, _verdict("allow"), False, id="own reviewer of Codex"),
    ],
)
async def test_codex_runs_a_request_only_after_a_clear_approval(
    tmp_path: Path, fixed: bool, verdict: str | None, runs: bool
) -> None:
    codex = shutil.which("codex")
    assert codex is not None
    server = _server(tmp_path, connection=fixed)
    env = {
        name: value
        for name, value in os.environ.items()
        if not name.startswith(("CODEX_", "OPENAI_", "OMNIGENT_"))
    }
    env |= {"CODEX_HOME": str(server.codex_home), CODEX_KEY_ENV: "test-key"}
    listed = subprocess.run(
        [codex, "debug", "models", "--bundled"],
        capture_output=True,
        check=True,
        env=env,
        timeout=60,
    )
    assert _REVIEWER in {model["slug"] for model in json.loads(listed.stdout)["models"]}
    person = _write_catalog(tmp_path / "catalog.json", json.loads(listed.stdout))
    _name_catalog(server.codex_home / "config.toml", person)
    marker = server.cwd / "marker.txt"
    gateway = _Gateway("echo made > marker.txt", verdict)
    with _serve(gateway) as url:
        connection = DeliveredConnection(
            "conn-1",
            url,
            "test-key",
            ({"id": _MODEL, "family": "codex", "default": True},),
            auth_mode=AUTH_VIRTUAL_KEY,
        )
        server.config_overrides = codex_config_overrides(connection)
        await server._prepare_launch_model_catalog(_MODEL)
        _run_turn(codex, server, env)

    assert set(gateway.reviews) == {_MODEL if fixed else _REVIEWER}
    assert {turn["model"] for turn in gateway.turns} == {_MODEL}
    assert marker.exists() is runs
