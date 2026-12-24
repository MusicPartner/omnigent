"""The ``request_secret`` tool keeps the secret out of the session, logs and stored verdicts."""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
from collections import deque
from pathlib import Path
from typing import Any

import psutil
import pytest

from omnigent._fork import patches

patches.install()

from omnigent.inner import request_secret_tool  # noqa: E402
from omnigent.inner.executor import Executor  # noqa: E402
from omnigent.native.owner_claim import read_owner_claim  # noqa: E402
from omnigent.runtime import pending_elicitations  # noqa: E402
from omnigent.runtime.harnesses import _executor_adapter  # noqa: E402
from omnigent.runtime.harnesses._executor_adapter import ExecutorAdapter  # noqa: E402
from omnigent.runtime.harnesses._scaffold import PolicyVerdictPayload  # noqa: E402
from omnigent.server import _elicitation_registry  # noqa: E402
from omnigent.server.feature_flags import (  # noqa: E402
    FEATURE_DEFINITIONS,
    Feature,
    resolve_feature_flags,
)
from omnigent.server.routes._sessions import orchestration  # noqa: E402
from omnigent.server.schemas import ElicitationResult  # noqa: E402

SECRET = "example-secret-value-123"
NAME = "EXAMPLE_API_KEY"
ARGS = {"name": NAME, "purpose": "Call the example API."}


class _StubExecutor(Executor):
    """Just enough executor to construct an adapter."""


class _TurnContext:
    """The turn surface the tool touches: elicit, emit and policy evaluation."""

    def __init__(self, reply: ElicitationResult, verdict: str = "POLICY_ACTION_ALLOW") -> None:
        self.reply = reply
        self.verdict = verdict
        self.session_id = "conv_secret"
        self.response_id = "resp_secret"
        self.asked: list[Any] = []
        self.emitted: list[Any] = []

    async def elicit(self, elicitation_id: str, params: Any) -> ElicitationResult:
        self.asked.append(params)
        return self.reply

    def emit(self, event: Any) -> None:
        self.emitted.append(event)

    async def evaluate_policy(self, evaluation_id: str, phase: str, data: Any) -> Any:
        return PolicyVerdictPayload(action=self.verdict)


@pytest.fixture
def secrets_root(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    monkeypatch.setattr(request_secret_tool, "enabled", lambda: True)
    monkeypatch.setattr(request_secret_tool, "_root", tmp_path)
    return tmp_path


def _adapter(ctx: _TurnContext) -> ExecutorAdapter:
    adapter = ExecutorAdapter(executor_factory=lambda: _StubExecutor())
    adapter._current_ctx = ctx  # type: ignore[assignment]
    adapter._current_agent = "agent"
    return adapter


def _items(ctx: _TurnContext) -> list[dict[str, Any]]:
    return [event.item for event in ctx.emitted]


@pytest.mark.asyncio
async def test_accepted_secret_reaches_a_file_and_never_the_session(
    secrets_root: Path, caplog: pytest.LogCaptureFixture
) -> None:
    ctx = _TurnContext(ElicitationResult(action="accept", content={"value": SECRET}))
    adapter = _adapter(ctx)

    with caplog.at_level(logging.DEBUG):
        result = await adapter._stable_tool_executor("request_secret", ARGS, call_id="call_1")

    # The tool result names the variable and the file, never the value.
    message = result["result"]
    assert f"Secret provided as {NAME}" in message
    assert SECRET not in json.dumps(result)
    [path] = list(secrets_root.rglob(NAME))
    assert path.read_text(encoding="utf-8") == SECRET
    assert str(path) in message
    # The card is a single hidden field, marked for the server's redaction.
    [params] = ctx.asked
    dumped = params.model_dump()
    assert request_secret_tool.is_secret_params(dumped)
    assert dumped["requestedSchema"]["properties"]["value"]["writeOnly"] is True
    # The transcript gets the call and its result, both completed, neither with the value.
    items = _items(ctx)
    assert [item["type"] for item in items] == ["function_call", "function_call_output"]
    assert {item["call_id"] for item in items} == {"call_1"}
    assert SECRET not in json.dumps(items)
    assert "call_1" in adapter._dispatched_call_ids
    assert SECRET not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "reply",
    [
        ElicitationResult(action="decline"),
        ElicitationResult(action="cancel"),
        ElicitationResult(action="accept", content={}),
    ],
    ids=["declined", "cancelled", "accepted-empty"],
)
async def test_unanswered_secret_stores_nothing(
    secrets_root: Path, reply: ElicitationResult
) -> None:
    ctx = _TurnContext(reply)
    result = await _adapter(ctx)._stable_tool_executor("request_secret", ARGS, call_id="call_2")
    assert result == {"result": f"The user did not provide {NAME}. Do not ask for it in chat."}
    assert not list(secrets_root.rglob("*"))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("args", "verdict", "expected"),
    [
        ({"name": "lower_case", "purpose": "x"}, "POLICY_ACTION_ALLOW", "not shown: name must"),
        ({"name": NAME, "purpose": " "}, "POLICY_ACTION_ALLOW", "not shown: purpose must"),
        (ARGS, "POLICY_ACTION_DENY", "request_secret was blocked"),
    ],
    ids=["bad-name", "no-purpose", "policy-deny"],
)
async def test_refused_call_never_shows_the_card(
    secrets_root: Path, args: dict[str, Any], verdict: str, expected: str
) -> None:
    ctx = _TurnContext(ElicitationResult(action="accept", content={"value": SECRET}), verdict)
    result = await _adapter(ctx)._stable_tool_executor("request_secret", args, call_id="call_3")
    assert expected in result["result"]
    assert ctx.asked == []


@pytest.mark.asyncio
async def test_a_failed_policy_check_blocks_the_card(
    secrets_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx = _TurnContext(ElicitationResult(action="accept", content={"value": SECRET}))

    async def fail(*_args: Any) -> Any:
        raise RuntimeError("evaluation failed")

    monkeypatch.setattr(ctx, "evaluate_policy", fail)
    result = await _adapter(ctx)._stable_tool_executor("request_secret", ARGS, call_id="call_6")
    assert result == {"result": "request_secret was blocked: policy check failed"}
    assert ctx.asked == []


@pytest.mark.asyncio
async def test_call_without_an_id_claims_the_observed_one(secrets_root: Path) -> None:
    ctx = _TurnContext(ElicitationResult(action="decline"))
    adapter = _adapter(ctx)
    adapter._pending_mcp_call_ids = deque(["call_seen", "call_next"])
    await adapter._stable_tool_executor("mcp__omnigent__request_secret", ARGS)
    assert {item["call_id"] for item in _items(ctx)} == {"call_seen"}
    assert list(adapter._pending_mcp_call_ids) == ["call_next"]


@pytest.mark.asyncio
async def test_flag_off_dispatches_like_any_tool(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(request_secret_tool, "enabled", lambda: False)
    dispatched: list[str] = []

    async def bridge(ctx: Any, agent: str, tool_name: str, args: Any, **kwargs: Any) -> Any:
        dispatched.append(tool_name)
        return {"result": "dispatched"}

    monkeypatch.setattr(_executor_adapter, "_bridge_one_dispatch", bridge)
    ctx = _TurnContext(ElicitationResult(action="decline"))
    result = await _adapter(ctx)._stable_tool_executor("request_secret", ARGS, call_id="call_4")
    assert result == {"result": "dispatched"}
    assert dispatched == ["request_secret"] and ctx.asked == []


def test_tool_is_listed_only_with_omnigent_tools_and_the_flag(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tools = [{"name": "sys_journal_read"}, {"name": "request_secret", "description": "user's"}]
    monkeypatch.setattr(request_secret_tool, "enabled", lambda: True)
    listed = _executor_adapter._normalize_tool_schemas(tools)
    assert [tool["name"] for tool in listed] == ["sys_journal_read", "request_secret"]
    assert listed[-1] is request_secret_tool.TOOL_SPEC
    assert _executor_adapter._normalize_tool_schemas([]) == []
    monkeypatch.setattr(request_secret_tool, "enabled", lambda: False)
    assert _executor_adapter._normalize_tool_schemas(tools[:1]) == tools[:1]


def test_store_secret_replaces_the_file_per_session(secrets_root: Path) -> None:
    first = request_secret_tool.store_secret("conv_a", NAME, "one")
    again = request_secret_tool.store_secret("conv_a", NAME, "two")
    other = request_secret_tool.store_secret("conv_b", NAME, "three")
    assert first == again and first != other
    assert first.read_text(encoding="utf-8") == "two"
    assert other.read_text(encoding="utf-8") == "three"
    if sys.platform != "win32":
        assert os.stat(first).st_mode & 0o777 == 0o600
        assert os.stat(first.parent).st_mode & 0o777 == 0o700


def _use_temp_folder(monkeypatch: pytest.MonkeyPatch, folder: Path) -> None:
    """Point this process's first use at *folder*, with nothing left for its real exit."""
    monkeypatch.setattr(tempfile, "tempdir", str(folder))
    monkeypatch.setattr(request_secret_tool, "_root", None)
    monkeypatch.setattr(request_secret_tool.atexit, "register", lambda *_args: None)


@pytest.mark.asyncio
async def test_shutdown_removes_only_the_adapters_own_secrets(secrets_root: Path) -> None:
    ctx = _TurnContext(ElicitationResult(action="accept", content={"value": SECRET}))
    adapter = _adapter(ctx)
    await adapter._stable_tool_executor("request_secret", ARGS, call_id="call_5")
    [own] = list(secrets_root.rglob(NAME))
    other = request_secret_tool.store_secret("conv_other", NAME, "other")

    await adapter.on_shutdown()

    assert not own.parent.exists()
    assert other.read_text(encoding="utf-8") == "other"


def test_first_use_removes_the_secrets_of_a_killed_process_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    script = (
        "import sys, tempfile, time\n"
        "import omnigent\n"
        "from omnigent.inner import request_secret_tool as tool\n"
        "tempfile.tempdir = sys.argv[1]\n"
        "print(tool.store_secret('conv_child', 'EXAMPLE_API_KEY', 'fake'), flush=True)\n"
        "time.sleep(120)\n"
    )
    _use_temp_folder(monkeypatch, tmp_path)
    unclaimed = tmp_path / "omnigent-secrets-unclaimed"
    unclaimed.mkdir()
    with subprocess.Popen(
        [sys.executable, "-c", script, str(tmp_path)], stdout=subprocess.PIPE, text=True
    ) as child:
        try:
            assert child.stdout is not None
            left = Path(child.stdout.readline().strip())
            assert left.read_text(encoding="utf-8") == "fake"
            request_secret_tool.store_secret("conv_a", NAME, "one")
            assert left.exists(), "the owner still runs"
            # A venv's python.exe can be a launcher; the claim names the real process.
            claim = read_owner_claim(left.parent.parent)
            assert claim is not None
            owner = psutil.Process(claim.pid)
            owner.kill()
            owner.wait(timeout=30)
        finally:
            child.kill()
    assert left.exists(), "a killed process cleans up nothing itself"

    monkeypatch.setattr(request_secret_tool, "_root", None)
    kept = request_secret_tool.store_secret("conv_b", NAME, "two")

    assert not left.parent.parent.exists()
    assert kept.exists() and unclaimed.exists()
    assert len(list(tmp_path.glob("omnigent-secrets-*/*/EXAMPLE_API_KEY"))) == 2


def test_a_linked_root_is_not_followed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target = tmp_path / "elsewhere"
    (target / "folder").mkdir(parents=True)
    # A claim that proves its owner gone, so only the link keeps the target safe.
    (target / "owner.pid").write_text("4242\npid_ns=none\n", encoding="utf-8")
    monkeypatch.setattr("omnigent.native.owner_claim.owner_is_gone", lambda *_a, **_k: True)
    temp = tmp_path / "temp"
    temp.mkdir()
    link = temp / "omnigent-secrets-link"
    if sys.platform == "win32":
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
    else:
        link.symlink_to(target, target_is_directory=True)
    _use_temp_folder(monkeypatch, temp)
    removed: list[Path] = []
    monkeypatch.setattr(shutil, "rmtree", lambda path, **_kwargs: removed.append(path))

    request_secret_tool.store_secret("conv_a", NAME, "one")

    assert removed == []


def test_a_locked_secret_keeps_the_owner_claim_for_the_next_try(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _use_temp_folder(monkeypatch, tmp_path)
    path = request_secret_tool.store_secret("conv_a", NAME, "one")
    root = path.parent.parent
    tried: list[Path] = []
    with monkeypatch.context() as locked:
        locked.setattr(shutil, "rmtree", lambda path, **_kwargs: tried.append(path))
        request_secret_tool._remove_root(root)
    assert tried == [path.parent], "the root and its claim are left alone"

    request_secret_tool._remove_root(root)
    assert not root.exists()


def _publish_card(session_id: str, elicitation_id: str, params: dict[str, Any]) -> None:
    pending_elicitations.record_publish(
        session_id,
        {
            "type": "response.elicitation_request",
            "elicitation_id": elicitation_id,
            "params": params,
        },
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("secret_card", [True, False], ids=["secret", "plain-form"])
async def test_server_keeps_no_secret_verdict(
    secret_card: bool, caplog: pytest.LogCaptureFixture
) -> None:
    pending_elicitations.reset_for_tests()
    _elicitation_registry.reset_for_tests()
    session_id, elicitation_id = "conv_server", "elicit_server"
    params = request_secret_tool.secret_card(NAME, "Call the example API.").model_dump()
    if not secret_card:
        params.pop(request_secret_tool.SECRET_PARAMS_KEY)
    _publish_card(session_id, elicitation_id, params)
    data = {"elicitation_id": elicitation_id, "action": "accept", "content": {"value": SECRET}}

    with caplog.at_level(logging.DEBUG):
        await orchestration._resolve_elicitation(session_id, data, None, None)

    stored = _elicitation_registry._harness_pre_resolved_elicitations.get(elicitation_id)
    # A plain form keeps its tombstone, which shows the secret case exercised that path.
    assert (stored is None) is secret_card
    assert pending_elicitations.lookup(elicitation_id, conversation_id=session_id) is None
    assert SECRET not in caplog.text
    _elicitation_registry.reset_for_tests()


def test_request_secret_flag_is_an_opt_in_runner_flag() -> None:
    [definition] = [d for d in FEATURE_DEFINITIONS if d.feature is Feature.REQUEST_SECRET]
    assert definition.owner == "runner"
    assert not definition.frontend_visible
    assert not resolve_feature_flags({}).enabled(Feature.REQUEST_SECRET)
    assert resolve_feature_flags({"OMNIGENT_FEATURES": "request_secret"}).enabled(
        Feature.REQUEST_SECRET
    )
