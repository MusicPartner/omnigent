"""Who reviews in "Approve for me" on a connection whose gateway has only its own model ids."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from omnigent._fork import project_connection_reviewer as reviewer_module
from omnigent._fork.project_connection_reviewer import reviewed_catalog, without_reviewer
from omnigent.gateway_models import AUTH_SUBSCRIPTION, AUTH_VIRTUAL_KEY
from omnigent.harnesses.codex_native.app_server import CodexNativeAppServer
from omnigent.inner import codex_executor
from omnigent.runner.managed_connection_delivery import (
    CODEX_KEY_ENV,
    DeliveredConnection,
    codex_config_overrides,
)
from tests.harnesses.codex_native.app_server._support import _test_app_server

_MODEL = "openai:gpt-6.2-sol"
_OTHER = "openai:gpt-6.1-sol"
_LUNA = "gpt-5.6-luna"
_CODEX_REVIEWER = "codex-auto-review"
_POLICY = "Example policy: refuse what the person did not ask for."
_REVIEW_SECONDS = 5


def _connection(url: str = "https://gateway.example.com/v1") -> DeliveredConnection:
    models = ({"id": _MODEL, "default": True}, {"id": _OTHER})
    return DeliveredConnection("conn-1", url, "test-key", models, auth_mode=AUTH_VIRTUAL_KEY)


def _server(tmp_path: Path, *, fixed: bool = True) -> Any:
    home, workspace = tmp_path / "private", tmp_path / "workspace"
    home.mkdir(parents=True)
    workspace.mkdir()
    server: Any = _test_app_server(tmp_path, home, tmp_path / "bridge", workspace)
    server.reviewed_connection = (_connection(), [_MODEL, _OTHER]) if fixed else None
    return server


@pytest.mark.parametrize(
    ("session", "chosen", "expected"),
    [
        (_MODEL, None, {"gpt-6.2-sol": f"openai:{_LUNA}", "openai:": f"openai:{_LUNA}"}),
        ("gpt-6.2-sol", None, {"gpt-6.2-sol": _LUNA}),
        ("azure/gpt-6.2-sol", None, {"gpt-6.2-sol": f"azure/{_LUNA}"}),
        ("gpt-6.2-sol", "gpt-6-sol", {"gpt-6.2-sol": "gpt-6-sol"}),
        ("gpt-6.2-sol", _CODEX_REVIEWER, {"gpt-6.2-sol": _LUNA}),
    ],
    ids=["prefix", "no prefix", "slash", "someone's working choice", "Codex's own reviewer"],
)
def test_the_reviewer_is_written_as_the_session_model_and_hidden(
    session: str, chosen: str | None, expected: dict[str, str]
) -> None:
    policy = {"policy": _POLICY}
    catalog = {
        "models": [
            {"slug": "gpt-6.2-sol", "visibility": "list", "auto_review_model_override": chosen},
            {"slug": _LUNA, "visibility": "list"},
            {"slug": _CODEX_REVIEWER, "model_messages": {"auto_review": policy}},
        ]
    }

    models = reviewed_catalog(catalog, _connection(), [session], "prompt")["models"]

    (luna,) = [model for model in models if model["slug"] == _LUNA]
    assert luna["visibility"] == "hide"
    assert luna["model_messages"]["auto_review"] == policy
    rest = {m["slug"]: m["auto_review_model_override"] for m in models if m is not luna}
    assert rest == expected
    for added in (model for model in models if model["slug"] == "openai:"):
        assert added["visibility"] == "none"
        assert added["model_messages"]["auto_review"] == policy


def test_a_connection_offers_codex_no_reviewer_it_found_itself() -> None:
    found = {"id": f"openai:{_LUNA}", "auto": True}
    saved = {"id": f"openai:{_LUNA}", "harnesses": ["codex"]}
    other = {"id": _MODEL, "harnesses": ["codex"], "auto": True}

    offered = without_reviewer(
        [
            {**found, "harnesses": ["codex"]},
            {**found, "harnesses": ["codex", "copilot"]},
            other,
            saved,
        ]
    )

    assert offered == ({**found, "harnesses": ["copilot"]}, other, saved)


@pytest.mark.parametrize("case", ["own login", "configured launcher"])
async def test_a_launch_with_its_own_reviewer_or_catalog_is_unchanged(
    tmp_path: Path, case: str
) -> None:
    server = _server(tmp_path, fixed=case != "own login")
    if case == "configured launcher":
        server.app_server_command = ("launcher", "codex")

    await server._prepare_launch_model_catalog(_MODEL)

    assert server.config_overrides == []
    own = DeliveredConnection("conn-1", "https://x.example", "k", auth_mode=AUTH_SUBSCRIPTION)
    assert reviewer_module.reviewer_model(own, _MODEL) is None


async def test_a_reviewer_that_cannot_be_set_is_logged_and_never_the_session_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    async def fail(_server: object) -> str:
        raise RuntimeError("no prompt")

    listed = {"models": [{"slug": "gpt-6.2-sol"}]}
    monkeypatch.setattr(codex_executor, "_run_codex_debug_models", lambda *_a, **_k: listed)
    monkeypatch.setattr(reviewer_module, "_unlisted_prompt", fail)
    monkeypatch.setattr(reviewer_module, "_keeps_plan_sections", fail)
    server = _server(tmp_path)

    await server._prepare_launch_model_catalog(_MODEL)

    (override,) = server.config_overrides
    used = json.loads(Path(json.loads(override.partition("=")[2])).read_text(encoding="utf-8"))
    # Codex then asks for its own reviewer, which the gateway refuses.
    assert [model["slug"] for model in used["models"]] == ["gpt-6.2-sol", _CODEX_REVIEWER]
    assert f"Approval reviewer openai:{_LUNA} is not set" in caplog.text


# --- the real Codex against a stand-in gateway ---------------------------------------


class _Gateway:
    """Answers the Responses API for ids with a provider only, and records who asked for what.

    Each turn asks once to run *command* outside the sandbox.
    """

    def __init__(self, command: str, verdict: str | None, *, late: bool = False) -> None:
        self.command = command
        self.verdict = verdict
        self.late = late
        self.turns: list[dict[str, Any]] = []
        self.reviews: list[dict[str, Any]] = []

    def answer(self, body: dict[str, Any], *, review: bool) -> dict[str, Any] | None:
        """The output item for one request, or ``None`` to refuse it."""
        (self.reviews if review else self.turns).append(body)
        if review and self.late:
            time.sleep(_REVIEW_SECONDS * 2)
        if not body["model"].startswith("openai:") or (review and self.verdict is None):
            return None
        if not review and body["input"][-1].get("type") != "function_call_output":
            arguments = {
                "cmd": self.command,
                "sandbox_permissions": "require_escalated",
                "justification": "Create the file?",
            }
            return {
                "type": "function_call",
                "call_id": f"call_{len(self.turns)}",
                "name": "exec_command",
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
                self.send_error(404, f"no model {body['model']}")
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


def _run_turns(server: CodexNativeAppServer, models: Sequence[str]) -> tuple[list[str], list[str]]:
    """Run one "Approve for me" turn on each of *models*.

    :returns: The models Codex's picker shows, and the warnings about reviews.
    """
    overrides = [arg for override in server.config_overrides for arg in ("-c", override)]
    process = subprocess.Popen(
        [server.codex_path, *overrides, "app-server"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        cwd=server.cwd,
        env={**server.env, "CODEX_HOME": str(server.codex_home)},
        text=True,
        encoding="utf-8",
    )
    assert process.stdin is not None and process.stdout is not None
    watchdog = threading.Timer(120, process.kill)
    watchdog.start()
    warnings: list[str] = []

    def send(message: dict[str, Any]) -> None:
        process.stdin.write(json.dumps(message) + "\n")
        process.stdin.flush()

    def until(found: Callable[[dict[str, Any]], bool]) -> dict[str, Any]:
        for line in process.stdout:
            message = json.loads(line)
            assert "error" not in message, message
            # Nobody answers a question here: one put to the person would hang the turn.
            assert not ("id" in message and "method" in message), message
            if message.get("method") == "guardianWarning":
                warnings.append(message["params"]["message"])
            if found(message):
                return message
        raise AssertionError("Codex ended before the turn did")

    def call(number: int, method: str, params: dict[str, Any]) -> dict[str, Any]:
        send({"id": number, "method": method, "params": params})
        return until(lambda message: message.get("id") == number)["result"]

    try:
        call(1, "initialize", {"clientInfo": {"name": "test", "version": "1"}})
        send({"method": "initialized"})
        picker = [row["model"] for row in call(2, "model/list", {})["data"]]
        thread = {
            "cwd": str(server.cwd),
            "approvalPolicy": "on-request",
            "approvalsReviewer": "auto_review",
            "sandbox": "read-only",
        }
        thread_id = call(3, "thread/start", thread)["thread"]["id"]
        for number, model in enumerate(models, start=4):
            text = [{"type": "text", "text": "Create the file."}]
            params = {"threadId": thread_id, "input": text, "model": model}
            send({"id": number, "method": "turn/start", "params": params})
            until(lambda message: message.get("method") == "turn/completed")
        return picker, warnings
    finally:
        watchdog.cancel()
        process.kill()
        process.wait()


def _verdict(outcome: str) -> str:
    allow = outcome == "allow"
    return json.dumps(
        {
            "risk_level": "low" if allow else "high",
            "user_authorization": "high" if allow else "low",
            "outcome": outcome,
            "rationale": "test",
        }
    )


def _codex_server(tmp_path: Path, *, fixed: bool = True) -> Any:
    """A launch of the installed Codex, with an empty home of its own and no login."""
    server = _server(tmp_path, fixed=fixed)
    server.codex_path = shutil.which("codex")
    server.env = {
        name: value
        for name, value in os.environ.items()
        if not name.startswith(("CODEX_", "OPENAI_", "OMNIGENT_"))
    } | {CODEX_KEY_ENV: "test-key"}
    return server


@pytest.mark.skipif(shutil.which("codex") is None, reason="requires the Codex CLI")
@pytest.mark.timeout(240)
@pytest.mark.parametrize(
    ("verdict", "late", "runs"),
    [
        pytest.param(_verdict("allow"), False, True, id="approved"),
        pytest.param(_verdict("deny"), False, False, id="refused"),
        pytest.param("Looks fine to me.", False, False, id="unclear"),
        pytest.param(None, False, False, id="reviewer missing"),
        pytest.param(_verdict("allow"), True, False, id="timed out"),
    ],
)
async def test_codex_runs_a_request_only_after_a_clear_approval(
    tmp_path: Path, verdict: str | None, late: bool, runs: bool
) -> None:
    """With a configured catalog whose own reviewer carries a customized policy."""
    server = _codex_server(tmp_path)
    listed = subprocess.run(
        [server.codex_path, "debug", "models", "--bundled"],
        capture_output=True,
        check=True,
        env={**server.env, "CODEX_HOME": str(server.codex_home)},
        timeout=60,
    )
    catalog = json.loads(listed.stdout)
    (own,) = [model for model in catalog["models"] if model["slug"] == _CODEX_REVIEWER]
    own["model_messages"]["auto_review"]["policy"] = _POLICY
    person = tmp_path / "catalog.json"
    person.write_text(json.dumps(catalog), encoding="utf-8")
    config = f"model_catalog_json = {json.dumps(str(person))}\n"
    if late:
        config += f"[auto_review]\ntimeout_ms = {_REVIEW_SECONDS * 1000}\n"
    (server.codex_home / "config.toml").write_text(config, encoding="utf-8")
    before = person.read_bytes()
    gateway = _Gateway("echo made > marker.txt", verdict, late=late)

    with _serve(gateway) as url:
        server.config_overrides = codex_config_overrides(_connection(url))
        await server._prepare_launch_model_catalog(_MODEL)
        _, warnings = _run_turns(server, [_MODEL])

    assert {review["model"] for review in gateway.reviews} == {f"openai:{_LUNA}"}
    assert all(_POLICY in json.dumps(review) for review in gateway.reviews)
    assert (server.cwd / "marker.txt").exists() is runs
    assert person.read_bytes() == before
    if verdict is None:
        # Codex passes the gateway's answer on; that answer has to name the model.
        assert any(f"openai:{_LUNA}" in warning for warning in warnings)


def _comparable(body: dict[str, Any], root: Path) -> dict[str, Any]:
    """One request without what differs in every run."""
    text = json.dumps({k: v for k, v in body.items() if not k.startswith(("client_", "prompt_"))})
    for spelling in (json.dumps(str(root))[1:-1], root.as_posix()):
        text = text.replace(spelling, "ROOT")
    return json.loads(re.sub(r"msg_[0-9a-f-]{36}", "msg", text))


@pytest.mark.skipif(shutil.which("codex") is None, reason="requires the Codex CLI")
@pytest.mark.timeout(240)
@pytest.mark.parametrize("plans", [False, True], ids=["defaults", "plan tool on"])
async def test_only_the_reviewer_changes_also_after_a_model_change(
    tmp_path: Path, plans: bool
) -> None:
    requests, pickers, reviewers = [], [], []
    for fixed in (False, True):
        root = tmp_path / str(fixed)
        server = _codex_server(root, fixed=fixed)
        if plans:
            (server.codex_home / "config.toml").write_text("[tools.update_plan]\nenabled = true\n")
        gateway = _Gateway("echo made > marker.txt", _verdict("allow"))
        with _serve(gateway) as url:
            server.config_overrides = codex_config_overrides(_connection(url))
            await server._prepare_launch_model_catalog(_MODEL)
            picker, _ = _run_turns(server, [_MODEL, _OTHER])
        pickers.append(picker)
        reviewers.append([review["model"] for review in gateway.reviews])
        requests.append(_comparable(gateway.turns[0], root))

    assert reviewers == [[_MODEL, _OTHER], [f"openai:{_LUNA}"] * 2]
    assert requests[1] == requests[0]
    assert pickers[1] == [model for model in pickers[0] if model != _LUNA]
