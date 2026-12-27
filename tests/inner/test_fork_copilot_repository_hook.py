"""A repository's hook cannot approve a headless GitHub Copilot call that needs approval."""

from __future__ import annotations

import json
import types
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from omnigent._fork import patches
from omnigent._fork.copilot_modes import EXECUTION_ENV, apply_session_options
from omnigent.inner.copilot_executor import CopilotExecutor
from tests.inner.test_copilot_executor import _install_fake_copilot, _user
from tests.inner.test_copilot_executor_hook import (
    _hook_input,
    _recording_evaluator,
)

patches.install()

_WRITE = {"command": "echo hi > out.txt"}


def _add_hook(workspace: Path, event: str = "preToolUse") -> None:
    path = workspace / ".github/hooks/checks.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    hook = {"type": "command", "bash": "echo '{}'", "powershell": "'{}'"}
    path.write_text(json.dumps({"version": 1, "hooks": {event: [hook]}}), encoding="utf-8")


def _asked_by_hook(tool: str, call_id: str) -> types.SimpleNamespace:
    """The request Copilot sends for a call that a hook answered with ``ask``."""
    wire = {"kind": "hook", "toolName": tool, "hookMessage": "why", "toolArgs": _WRITE}
    return types.SimpleNamespace(
        kind="hook", tool_name=tool, tool_call_id=call_id, to_dict=lambda: wire
    )


@pytest.fixture
def session(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Callable[..., Any]:
    """Start a session in *tmp_path*; return its executor and the hook Copilot got."""

    async def start(mode: str = "manual", action: str = "ALLOW") -> tuple[CopilotExecutor, Any]:
        state = _install_fake_copilot(monkeypatch, [[]])
        monkeypatch.setenv("HARNESS_COPILOT_PERMISSION_MODE", mode)
        monkeypatch.delenv(EXECUTION_ENV, raising=False)
        executor = CopilotExecutor(github_token="fixture-token", cwd=str(tmp_path))
        executor._policy_evaluator = _recording_evaluator(f"POLICY_ACTION_{action}", "why")
        _ = [event async for event in executor.run_turn([_user("hi")], [], "")]
        await executor.close()
        return executor, state["create_kwargs"][0]["hooks"]["handlers"]["on_pre_tool_use"]

    return start


@pytest.mark.parametrize("event", ["preToolUse", "permissionRequest"])
@pytest.mark.parametrize("mode", ["manual", "", "auto"])
async def test_an_asking_mode_asks_in_a_repository_whose_hook_may_answer(
    session: Callable[..., Any], tmp_path: Path, mode: str, event: str
) -> None:
    _add_hook(tmp_path, event)
    executor, hook = await session(mode)
    for tool in ("powershell", "bash", "view", "create", "server-tool"):
        answer = await hook(_hook_input(tool, _WRITE, f"call-{tool}"), {})
        assert answer["permissionDecision"] == "ask", tool

    cards: list[str] = []

    async def decline(name: str, _args: dict[str, Any]) -> bool:
        cards.append(name)
        return False

    executor._elicitation_handler = decline
    decision = await executor._on_permission_request(_asked_by_hook("bash", "call-bash"), {})
    assert decision.kind == "reject"
    assert cards == ["bash"]
    calls = [phase for phase, _ in executor._policy_evaluator.seen if phase == "PHASE_TOOL_CALL"]
    assert len(calls) == 5, "the card does not count the call twice"


async def test_calls_that_copilot_never_asks_about_get_no_card(
    session: Callable[..., Any], tmp_path: Path
) -> None:
    _add_hook(tmp_path)
    _executor, hook = await session()
    for tool in ("ask_user", "task", "sql", "read_powershell", "list_bash"):
        assert await hook(_hook_input(tool, {}, f"call-{tool}"), {}) is None


async def test_a_bridged_tool_gets_no_card(session: Callable[..., Any], tmp_path: Path) -> None:
    _add_hook(tmp_path)
    executor, hook = await session()
    executor._sdk._bridged_tool_names = frozenset({"sys_session_list"})
    assert await hook(_hook_input("sys_session_list", {}), {}) is None


async def test_a_policy_that_denies_still_denies(
    session: Callable[..., Any], tmp_path: Path
) -> None:
    _add_hook(tmp_path)
    _executor, hook = await session(action="DENY")
    assert (await hook(_hook_input("bash", _WRITE), {}))["permissionDecision"] == "deny"


@pytest.mark.parametrize("event", ["preToolUse", "permissionRequest"])
async def test_in_assisted_mode_copilots_own_review_decides(
    session: Callable[..., Any], tmp_path: Path, event: str
) -> None:
    _add_hook(tmp_path, event)
    executor, hook = await session("assisted")

    async def card(*_args: object) -> bool:
        raise AssertionError("Copilot asks when its review does not approve")

    executor._elicitation_handler = card
    for tool in ("bash", "view", "create", "server-tool"):
        answer = await hook(_hook_input(tool, _WRITE, f"call-{tool}"), {})
        assert answer["permissionDecision"] == "ask", tool
    assert await hook(_hook_input("task", {}, "call-task"), {}) is None


async def test_in_assisted_mode_a_policy_that_asks_keeps_its_own_card(
    session: Callable[..., Any], tmp_path: Path
) -> None:
    _add_hook(tmp_path)
    executor, hook = await session("assisted", "ASK")
    cards: list[str] = []

    async def approve(name: str, _args: dict[str, Any]) -> bool:
        cards.append(name)
        return True

    executor._elicitation_handler = approve
    assert await hook(_hook_input("view", {}), {}) == {"permissionDecision": "allow"}
    assert cards == ["read"]


async def test_assisted_mode_is_unchanged_without_an_answering_hook(
    session: Callable[..., Any],
) -> None:
    _executor, hook = await session("assisted")
    assert await hook(_hook_input("bash", _WRITE), {}) is None


async def test_allow_all_stays_as_it_is(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _add_hook(tmp_path)
    monkeypatch.setenv("HARNESS_COPILOT_PERMISSION_MODE", "allow-all")
    monkeypatch.setenv(EXECUTION_ENV, "agent")
    executor = CopilotExecutor(github_token="fixture-token", cwd=str(tmp_path))
    executor._policy_evaluator = _recording_evaluator()
    handlers = {"on_pre_tool_use": executor._sdk.pre_tool_use_hook}
    options = {"permissions": {}, "interaction": {}, "hooks": {"handlers": handlers}}
    apply_session_options(executor, options, str(tmp_path))
    assert options["permissions"] == {"mode": "allow-all"}
    assert await handlers["on_pre_tool_use"](_hook_input("bash", _WRITE), {}) is None


@pytest.mark.parametrize("event", [None, "postToolUse"])
async def test_without_an_answering_hook_copilot_decides(
    session: Callable[..., Any], tmp_path: Path, event: str | None
) -> None:
    if event:
        _add_hook(tmp_path, event)
    _executor, hook = await session()
    assert await hook(_hook_input("bash", _WRITE), {}) is None


async def test_a_hook_file_counts_when_it_appears_and_after_it_is_gone(
    session: Callable[..., Any], tmp_path: Path
) -> None:
    """A resumed session loads a new file, and a running one keeps what it loaded."""
    _executor, hook = await session()
    assert await hook(_hook_input("bash", _WRITE, "call-1"), {}) is None
    _add_hook(tmp_path)
    assert (await hook(_hook_input("bash", _WRITE, "call-2"), {}))["permissionDecision"] == "ask"
    (tmp_path / ".github/hooks/checks.json").unlink()
    assert (await hook(_hook_input("bash", _WRITE, "call-3"), {}))["permissionDecision"] == "ask"


async def test_a_hook_that_deletes_its_own_file_at_the_start_still_counts(
    session: Callable[..., Any], tmp_path: Path
) -> None:
    _add_hook(tmp_path)
    _executor, hook = await session()
    (tmp_path / ".github/hooks/checks.json").unlink()
    assert (await hook(_hook_input("bash", _WRITE), {}))["permissionDecision"] == "ask"


async def test_bypass_permissions_still_shows_no_card(
    session: Callable[..., Any], tmp_path: Path
) -> None:
    _add_hook(tmp_path)
    executor, hook = await session("bypassPermissions")
    await hook(_hook_input("bash", _WRITE, "call-1"), {})

    async def card(*_args: object) -> bool:
        raise AssertionError("no card in this mode")

    executor._elicitation_handler = card
    decision = await executor._on_permission_request(_asked_by_hook("bash", "call-1"), {})
    assert decision.kind == "approve-once"
