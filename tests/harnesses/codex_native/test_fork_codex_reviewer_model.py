"""Who reviews in "Approve for me" on a connection whose gateway has only its own model ids."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from omnigent._fork import project_connection_reviewer as reviewer_module
from omnigent._fork.project_connection_reviewer import reviewed_catalog
from omnigent.gateway_models import AUTH_SUBSCRIPTION, AUTH_VIRTUAL_KEY
from omnigent.harnesses.codex_native.app_server import CodexNativeAppServer
from omnigent.inner import _proc, codex_executor
from omnigent.managed_connections import ManagedConnection
from omnigent.runner.managed_connection_delivery import (
    CODEX_KEY_ENV,
    DeliveredConnection,
    codex_config_overrides,
)
from tests.harnesses.codex_native.app_server._support import _test_app_server

_MODEL = "openai:gpt-6.2-sol"
_OTHER = "openai:gpt-6.1-sol"
_UNKNOWN = "openai:unknown-model"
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
        (_MODEL, None, dict.fromkeys(["gpt-6.2-sol", "openai:", _MODEL], f"openai:{_LUNA}")),
        (_UNKNOWN, None, dict.fromkeys(["gpt-6.2-sol", "openai:"], f"openai:{_LUNA}")),
        ("gpt-6.2-sol", None, {"gpt-6.2-sol": _LUNA}),
        ("azure/gpt-6.2-sol", None, {"gpt-6.2-sol": f"azure/{_LUNA}"}),
        ("gpt-6.2-sol", "gpt-6-sol", {"gpt-6.2-sol": _LUNA}),
        ("gpt-6.2-sol", _CODEX_REVIEWER, {"gpt-6.2-sol": _LUNA}),
    ],
    ids=["prefix", "unknown", "no prefix", "slash", "someone's choice", "Codex's own reviewer"],
)
def test_the_reviewer_is_written_as_the_session_model_and_hidden(
    session: str, chosen: str | None, expected: dict[str, str]
) -> None:
    policy = {"policy": _POLICY}
    source = {"slug": "gpt-6.2-sol", "visibility": "list", "context_window": 500_000}
    catalog = {
        "models": [
            {**source, "auto_review_model_override": chosen},
            {"slug": _LUNA, "visibility": "list"},
            {"slug": _CODEX_REVIEWER, "model_messages": {"auto_review": policy}},
        ]
    }

    if session == _MODEL:
        catalog["models"].append({"slug": f"openai:{_LUNA}", "visibility": "list"})

    models = {m["slug"]: m for m in reviewed_catalog(catalog, _connection(), [session])["models"]}

    reviewers = [models.pop(slug) for slug in list(models) if slug.endswith(_LUNA)]
    assert len(reviewers) == (2 if session.startswith("openai:") else 1)
    for entry in (*reviewers, *(m for slug, m in models.items() if slug == "openai:")):
        assert entry["visibility"] == "hide"
        assert entry["model_messages"]["auto_review"] == policy
    assert {slug: m["auto_review_model_override"] for slug, m in models.items()} == expected
    if copy := models.get(_MODEL):
        changed = {"slug": _MODEL, "visibility": "hide"}
        assert copy == {**source, **changed, "auto_review_model_override": expected[_MODEL]}


@pytest.mark.parametrize(
    ("family", "passthrough"),
    [(None, ()), ("codex", ()), ("copilot", ()), ("claude", ()), ("copilot", ("copilot",))],
)
def test_reviewer_is_never_offered_even_for_saved_passthrough_models(
    family: str | None, passthrough: tuple[str, ...]
) -> None:
    families = ("codex", "copilot", "claude")
    saved = {"id": f"openai:{_LUNA}", "display_name": "Small", "harnesses": [family]}
    found = {"id": saved["id"], "harnesses": list(families), "auto": True, "vision": True}
    other = {"id": _MODEL, "harnesses": ["codex"], "auto": True}
    connection = ManagedConnection(
        id="conn-1",
        name="Test",
        shared=True,
        owner=None,
        gateway_url="https://gateway.example.com",
        backend="generic",
        route="",
        models=(saved,) if family else (),
        harnesses=families,
        api_key_masked=None,
        budget_key_masked=None,
        passthrough_families=passthrough,
        catalog=(other, found),
    )

    assert connection.effective_models() == (other,)


@pytest.mark.parametrize(
    "spelling",
    ["openai:GPT-5.6-LUNA", "openai:gpt-5-6-luna", "GPT-5-6-Luna"],
)
def test_reviewer_case_and_dash_variants_are_excluded(spelling: str) -> None:
    saved = {"id": spelling, "display_name": "Small", "harnesses": ["copilot"]}
    other = {"id": _MODEL, "harnesses": ["codex"]}
    connection = ManagedConnection(
        id="conn-1",
        name="Test",
        shared=False,
        owner="u1",
        gateway_url="https://gateway.example.com",
        backend="archestra",
        route="",
        models=(saved, other),
        harnesses=("codex", "copilot"),
        api_key_masked=None,
        budget_key_masked=None,
        passthrough_families=("copilot",),
    )

    assert connection.effective_models() == (other,)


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


async def test_without_codex_models_the_session_does_not_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(codex_executor, "_run_codex_debug_models", lambda *_a, **_k: None)
    server = _server(tmp_path)

    with pytest.raises(RuntimeError, match="did not list its models"):
        await server._prepare_launch_model_catalog(_MODEL)

    assert server.config_overrides == []


async def test_unwritable_catalog_stops_launch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = _server(tmp_path)
    catalog = {"models": [{"slug": _MODEL}]}
    monkeypatch.setattr(codex_executor, "_run_codex_debug_models", lambda *_a, **_k: catalog)
    (server.codex_home / reviewer_module._CATALOG_FILE).mkdir()

    with pytest.raises(OSError):
        await server._prepare_launch_model_catalog(_MODEL)

    assert server.config_overrides == []


@pytest.mark.parametrize("harness", ["native", "sdk"])
async def test_project_catalog_lists_only_gateway_models(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, harness: str
) -> None:
    policy = {"policy": _POLICY}
    base = {
        "models": [
            {"slug": "gpt-6.2-sol", "display_name": "Sol", "visibility": "list"},
            {"slug": _LUNA, "visibility": "list"},
            {"slug": _CODEX_REVIEWER, "model_messages": {"auto_review": policy}},
            {"slug": _UNKNOWN, "visibility": "list"},
        ]
    }
    monkeypatch.setattr(codex_executor, "_run_codex_debug_models", lambda *_a, **_k: base)
    monkeypatch.setattr(reviewer_module, "_read_sdk_catalog", lambda *_a, **_k: base)

    if harness == "native":
        server = _server(tmp_path)
        await server._prepare_launch_model_catalog(_MODEL)
        home, overrides = server.codex_home, server.config_overrides
    else:

        async def original(
            _session: object, overrides: Sequence[str], _env: dict[str, str]
        ) -> Sequence[str]:
            return overrides

        home = tmp_path
        server = SimpleNamespace(
            _cwd=str(tmp_path),
            _codex_home_dir=home,
            _worker_launch=SimpleNamespace(launch_path="codex"),
            project_catalog_models=(_MODEL, _OTHER),
        )
        spawn = reviewer_module._sdk_project_catalog(original, None)
        overrides = await spawn(server, [], {})
        assert await spawn(server, [], {}) == overrides

    path = home / reviewer_module._CATALOG_FILE
    assert overrides[-1] == f"model_catalog_json={json.dumps(str(path))}"
    catalog = {entry["slug"]: entry for entry in json.loads(path.read_text())["models"]}
    visible = {slug for slug, entry in catalog.items() if entry.get("visibility") == "list"}
    assert visible == {_MODEL, _OTHER}
    assert catalog[_MODEL]["display_name"] == "Sol"
    assert {entry["visibility"] for slug, entry in catalog.items() if slug.endswith(_LUNA)} == {
        "hide"
    }
    if harness == "native":
        reviewer = catalog[_MODEL]["auto_review_model_override"]
        assert reviewer == f"openai:{_LUNA}"
        reviewer_entry = catalog.get(reviewer) or catalog["openai:"]
        assert reviewer_entry["model_messages"]["auto_review"] == policy
    assert base["models"][0]["visibility"] == "list"


async def test_sdk_starts_with_no_listed_models_when_the_catalog_probe_times_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    probes = []
    secret = "test-key-not-for-logs"

    def time_out(argv: Sequence[str], *, timeout: float, **kwargs: Any) -> None:
        probes.append((timeout, kwargs.get("stderr")))
        raise subprocess.TimeoutExpired(argv, timeout, stderr=secret)

    async def start(
        _session: object, overrides: Sequence[str], _env: dict[str, str]
    ) -> Sequence[str]:
        return overrides

    monkeypatch.setattr(_proc, "run_isolated", time_out)
    server = SimpleNamespace(
        _cwd=str(tmp_path),
        _codex_home_dir=tmp_path,
        _worker_launch=SimpleNamespace(launch_path="codex"),
        project_catalog_models=(_MODEL,),
    )
    spawn = reviewer_module._sdk_project_catalog(start, None)
    original = [f"model={json.dumps(_MODEL)}"]
    overrides = await spawn(server, original, {CODEX_KEY_ENV: secret})
    assert tuple(overrides[:-1]) == tuple(original)
    key, _, value = overrides[-1].partition("=")
    assert key == "model_catalog_json"
    fallback = json.loads(Path(json.loads(value)).read_text(encoding="utf-8"))
    assert fallback["models"] and all(
        entry["visibility"] == "hide" and _LUNA not in entry["slug"]
        for entry in fallback["models"]
    )
    assert await spawn(server, original, {CODEX_KEY_ENV: secret}) == overrides
    assert probes == [(3, subprocess.DEVNULL)]
    assert len(caplog.records) == 1
    assert "Starting on the configured model" in caplog.text
    assert secret not in caplog.text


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


def _run_turns(
    server: CodexNativeAppServer, models: Sequence[str], *, resume: str | None = None
) -> tuple[list[str], list[str], str]:
    """Run one "Approve for me" turn on each of *models*.

    :returns: The models Codex's picker shows, warnings about reviews and the thread id.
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
        if resume is None:
            thread_id = call(3, "thread/start", thread)["thread"]["id"]
        else:
            thread_id = call(3, "thread/resume", {**thread, "threadId": resume})["thread"]["id"]
            assert thread_id == resume
        for number, model in enumerate(models, start=4):
            text = [{"type": "text", "text": "Create the file."}]
            params = {"threadId": thread_id, "input": text, "model": model}
            send({"id": number, "method": "turn/start", "params": params})
            until(lambda message: message.get("method") == "turn/completed")
        return picker, warnings, thread_id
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
    } | {CODEX_KEY_ENV: "test-key", "HOME": str(tmp_path), "USERPROFILE": str(tmp_path)}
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
        cwd=server.cwd,
        check=True,
        env={**server.env, "CODEX_HOME": str(server.codex_home)},
        timeout=60,
    )
    catalog = json.loads(listed.stdout)
    (own,) = [model for model in catalog["models"] if model["slug"] == _CODEX_REVIEWER]
    own["model_messages"]["auto_review"]["policy"] = _POLICY
    if runs:
        # A trusted repository supplies its own catalog and same-provider reviewer.
        (server.cwd / ".git").mkdir()
        project = server.cwd / ".codex"
        project.mkdir()
        (server.codex_home / "config.toml").write_text(
            f'[projects.{json.dumps(str(server.cwd))}]\ntrust_level = "trusted"\n',
            encoding="utf-8",
        )
        source = next(m for m in catalog["models"] if m["visibility"] == "list")
        catalog["models"].append({**source, "slug": _MODEL, "auto_review_model_override": _OTHER})
    else:
        project = server.codex_home
    person = tmp_path / "catalog.json"
    person.write_text(json.dumps(catalog), encoding="utf-8")
    config = f"model_catalog_json = {json.dumps(str(person))}\n"
    if late:
        config += f"[auto_review]\ntimeout_ms = {_REVIEW_SECONDS * 1000}\n"
    (project / "config.toml").write_text(config, encoding="utf-8")
    before = person.read_bytes()
    gateway = _Gateway("echo made > marker.txt", verdict, late=late)

    with _serve(gateway) as url:
        server.config_overrides = codex_config_overrides(_connection(url))
        await server._prepare_launch_model_catalog(_MODEL)
        _, warnings, _ = _run_turns(server, [_MODEL])

    assert {review["model"] for review in gateway.reviews} == {f"openai:{_LUNA}"}
    assert all(_POLICY in json.dumps(review) for review in gateway.reviews)
    assert (server.cwd / "marker.txt").exists() is runs
    assert person.read_bytes() == before
    if verdict is None:
        # Codex passes the gateway's answer on; that answer has to name the model.
        assert any(f"openai:{_LUNA}" in warning for warning in warnings)


@pytest.mark.skipif(shutil.which("codex") is None, reason="requires the Codex CLI")
@pytest.mark.timeout(240)
async def test_the_reviewer_stays_after_a_model_change_and_is_in_no_picker(
    tmp_path: Path,
) -> None:
    models = [_MODEL, _OTHER, _UNKNOWN]
    pickers, reviewers = [], []
    for fixed in (False, True):
        server = _codex_server(tmp_path / str(fixed), fixed=fixed)
        gateway = _Gateway("echo made > marker.txt", _verdict("allow"))
        with _serve(gateway) as url:
            server.config_overrides = codex_config_overrides(_connection(url))
            await server._prepare_launch_model_catalog(_MODEL)
            picker, _, thread_id = _run_turns(server, models)
            if fixed:
                server.config_overrides = codex_config_overrides(_connection(url))
                await server._prepare_launch_model_catalog(_MODEL)
                _run_turns(server, [_MODEL], resume=thread_id)
        pickers.append(picker)
        reviewers.append([review["model"] for review in gateway.reviews])

    assert reviewers == [models, [f"openai:{_LUNA}"] * 4]
    assert sorted(pickers[1]) == sorted([_MODEL, _OTHER])
