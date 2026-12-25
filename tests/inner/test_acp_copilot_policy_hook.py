"""Every Copilot CLI (ACP) tool call reaches Omnigent's TOOL_CALL policy once."""

from __future__ import annotations

import json
import os
from collections.abc import AsyncGenerator, AsyncIterator, Callable
from pathlib import Path
from types import SimpleNamespace

import pytest

from omnigent._fork import patches
from omnigent.inner import acp_copilot_policy_hook as hook
from omnigent.inner.acp_executor import AcpAgentConfig, AcpExecutor
from omnigent.inner.executor import (
    ExecutorError,
    ExecutorEvent,
    ToolCallComplete,
    ToolCallRequest,
    ToolCallStatus,
    TurnComplete,
)

patches.install()

_REASON = hook.HOOK_REASON


def _request(kind: str, title: str, raw: dict[str, object]) -> dict[str, object]:
    return {
        "toolCall": {
            "toolCallId": "t1",
            "title": f"{title}: {_REASON}",
            "kind": kind,
            "rawInput": raw,
        },
        "options": [{"optionId": "once", "kind": "allow_once", "name": "Allow"}],
    }


@pytest.fixture
def hook_file(tmp_path: Path) -> Path:
    path = hook.ensure_hook_file(tmp_path)
    assert path is not None
    return path


def _executor(
    action: str, hook_path: Path | None, *, ask: bool | None = None, mode: str | None = None
) -> tuple[AcpExecutor, list[tuple[str, dict]]]:
    settings = {} if mode is None else {"permission_mode": mode}
    ex = AcpExecutor(AcpAgentConfig(command="copilot --acp", **settings))
    calls: list[tuple[str, dict]] = []

    async def evaluate(phase: str, data: dict) -> SimpleNamespace:
        calls.append((data["name"], data["arguments"]))
        return SimpleNamespace(action=action)

    async def elicit(name: str, arguments: dict) -> bool:
        return bool(ask)

    ex._policy_evaluator = evaluate  # type: ignore[assignment]
    if hook_path is not None:  # as after a spawn that set the ask-all variable
        setattr(ex, hook._HOOK_PATH_ATTR, hook_path)
    if ask is not None:
        ex._elicitation_handler = elicit  # type: ignore[assignment]
    return ex, calls


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ("copilot --acp", True),
        pytest.param(
            "C:\\Tools\\copilot.exe --acp",
            True,
            marks=pytest.mark.skipif(
                os.name != "nt", reason="a Windows path splits only on Windows"
            ),
        ),
        ('"C:/Program Files/gh/copilot.cmd" --acp', True),
        ("goose acp", False),
        ("copilot-helper --acp", False),
        ("", False),
        ("copilot 'unterminated", False),
    ],
)
def test_is_copilot_command(command: str, expected: bool) -> None:
    assert hook.is_copilot_command(command) is expected


def test_the_agent_of_an_executor_is_known_or_the_launch_fails() -> None:
    assert hook.drives_copilot_cli(AcpExecutor(AcpAgentConfig(command="copilot --acp")))
    assert not hook.drives_copilot_cli(AcpExecutor(AcpAgentConfig(command="goose acp")))
    with pytest.raises(AttributeError):
        hook.drives_copilot_cli(SimpleNamespace(_agent=SimpleNamespace(command="copilot --acp")))


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("acp_policy_all_tools", True),
        (" usage_page , acp_policy_all_tools ", True),
        ("acp_policy_all_tools,-acp_policy_all_tools", False),
        ("usage_page", False),
        ("", False),
    ],
)
def test_opted_in_reads_the_release_feature(value: str, expected: bool) -> None:
    assert hook.opted_in({"OMNIGENT_FEATURES": value}) is expected


def test_opted_in_ignores_the_removed_variable() -> None:
    assert hook.opted_in({"OMNIGENT_ACP_POLICY_ALL_TOOLS": "1"}) is False


def test_copilot_home_prefers_override(tmp_path: Path) -> None:
    assert hook.copilot_home({"COPILOT_HOME": str(tmp_path)}) == tmp_path


def test_hook_file_asks_for_every_tool_only_under_the_env_var() -> None:
    parsed = json.loads(hook.hook_file_content())
    [entry] = parsed["hooks"]["preToolUse"]
    assert hook.ASK_ALL_ENV in entry["powershell"] and hook.ASK_ALL_ENV in entry["bash"]
    assert '"permissionDecision": "ask"' in entry["powershell"]
    assert entry["timeoutSec"] == 10


def test_ensure_hook_file_writes_once_and_repairs(tmp_path: Path) -> None:
    path = hook.ensure_hook_file(tmp_path)
    assert path is not None
    assert path == tmp_path / "hooks" / hook.HOOK_FILE_NAME
    assert path.read_text(encoding="utf-8") == hook.hook_file_content()
    path.write_text("stale", encoding="utf-8")
    assert hook.ensure_hook_file(tmp_path) == path
    assert path.read_text(encoding="utf-8") == hook.hook_file_content()


def test_ensure_hook_file_reports_an_unwritable_home(tmp_path: Path) -> None:
    blocker = tmp_path / "file"
    blocker.write_text("x", encoding="utf-8")
    assert hook.ensure_hook_file(blocker) is None


def test_strip_hook_reason_names_the_tool_plainly() -> None:
    params = _request("read", "view", {"path": "a.txt"})
    plain, from_hook = hook.strip_hook_reason(params)
    assert from_hook and plain["toolCall"]["title"] == "view"
    assert params["toolCall"]["title"].endswith(_REASON)
    assert hook.strip_hook_reason({"toolCall": {"title": "echo hi"}}) == (
        {"toolCall": {"title": "echo hi"}},
        False,
    )


def test_strip_hook_reason_falls_back_to_the_kind() -> None:
    plain, from_hook = hook.strip_hook_reason(
        {"toolCall": {"title": f": {_REASON}", "kind": "read"}}
    )
    assert from_hook and plain["toolCall"]["title"] == "read"


@pytest.mark.parametrize(
    ("opt_in", "command", "evaluator", "expected"),
    [
        ("acp_policy_all_tools", "copilot --acp", True, "1"),
        ("", "copilot --acp", True, None),
        ("acp_policy_all_tools", "goose acp", True, None),
        ("", "copilot --acp", False, None),
    ],
)
def test_spawn_env_asks_only_for_an_opted_in_copilot_with_policies(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    opt_in: str,
    command: str,
    evaluator: bool,
    expected: str | None,
) -> None:
    monkeypatch.setenv("COPILOT_HOME", str(tmp_path))
    monkeypatch.setenv("OMNIGENT_FEATURES", opt_in)
    ex = AcpExecutor(AcpAgentConfig(command=command))
    if evaluator:
        ex._policy_evaluator = lambda *_: None  # type: ignore[assignment,return-value]
    env = ex._build_spawn_env()
    assert env.get(hook.ASK_ALL_ENV) == expected
    assert (tmp_path / "hooks" / hook.HOOK_FILE_NAME).exists() is (expected is not None)
    # The CLI reads the hooks folder of the COPILOT_HOME the file was written to.
    assert (env.get("COPILOT_HOME") == str(tmp_path)) is hook.is_copilot_command(command)


def test_the_setting_applies_to_the_next_launch_when_it_changes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("COPILOT_HOME", str(tmp_path))
    ex = AcpExecutor(AcpAgentConfig(command="copilot --acp"))
    ex._policy_evaluator = lambda *_: None  # type: ignore[assignment,return-value]
    asked = []
    for features in ("acp_policy_all_tools", "", "acp_policy_all_tools"):
        monkeypatch.setenv("OMNIGENT_FEATURES", features)
        env = ex._build_spawn_env()
        asked.append(
            (env.get(hook.ASK_ALL_ENV), (tmp_path / "hooks" / hook.HOOK_FILE_NAME).exists())
        )
    assert asked == [("1", True), (None, False), ("1", True)]


def test_missing_evaluator_refuses_an_opted_in_copilot_launch(tmp_path: Path) -> None:
    with pytest.raises(hook.HookUnavailableError, match="policy evaluator"):
        hook.prepare_spawn_env(
            {},
            has_policies=False,
            workspace=str(tmp_path),
            environ={"COPILOT_HOME": str(tmp_path), "OMNIGENT_FEATURES": "acp_policy_all_tools"},
        )


def test_unwritable_hook_refuses_an_opted_in_copilot_launch(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    blocker = tmp_path / "file"
    blocker.write_text("x", encoding="utf-8")
    monkeypatch.setenv("COPILOT_HOME", str(blocker))
    monkeypatch.setenv("OMNIGENT_FEATURES", "acp_policy_all_tools")
    ex = AcpExecutor(AcpAgentConfig(command="copilot --acp"))
    ex._policy_evaluator = lambda *_: None  # type: ignore[assignment,return-value]
    with pytest.raises(hook.HookUnavailableError, match=r"acp_policy\.all_tools"):
        ex._build_spawn_env()


def test_launch_with_the_setting_off_removes_the_hook_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    path = hook.ensure_hook_file(tmp_path)
    assert path is not None
    monkeypatch.setenv("COPILOT_HOME", str(tmp_path))
    monkeypatch.setenv("OMNIGENT_FEATURES", "")
    AcpExecutor(AcpAgentConfig(command="copilot --acp"))._build_spawn_env()
    assert not path.exists()


async def test_hook_titled_request_keeps_the_card_unless_this_spawn_asked_for_all() -> None:
    ex, calls = _executor("POLICY_ACTION_ALLOW", None, ask=False)
    allowed, _ = await ex._decide_permission(_request("read", "view", {"path": "a.txt"}))
    assert allowed is False  # the user was asked and declined; no fast-path approval
    assert len(calls) == 1


async def test_read_only_call_allowed_by_policy_is_evaluated_once_without_a_card(
    hook_file: Path,
) -> None:
    ex, calls = _executor("POLICY_ACTION_ALLOW", hook_file, ask=False)
    allowed, option = await ex._decide_permission(_request("read", "view", {"path": "a.txt"}))
    assert (allowed, option) == (True, None)
    assert calls == [("sys_os_read", {"path": "a.txt", "paths": ["a.txt"]})]


async def test_read_only_call_denied_by_policy_is_blocked(hook_file: Path) -> None:
    ex, calls = _executor("POLICY_ACTION_DENY", hook_file, ask=True)
    assert await ex._decide_permission(_request("read", "view", {"path": "a"})) == (False, None)
    assert len(calls) == 1


async def test_read_only_call_policy_asks_goes_to_the_user_once(hook_file: Path) -> None:
    ex, calls = _executor("POLICY_ACTION_ASK", hook_file, ask=True)
    allowed, _ = await ex._decide_permission(_request("read", "view", {"path": "a"}))
    assert allowed is True and len(calls) == 1


@pytest.mark.parametrize(
    ("action", "settled"),
    [
        ("POLICY_ACTION_ALLOW", True),
        ("POLICY_ACTION_UNSPECIFIED", True),
        ("POLICY_ACTION_DENY", False),
        *((action, None) for action in ("POLICY_ACTION_FUTURE", "deny", "allow", "pending", "")),
    ],
)
async def test_only_a_verdict_this_version_knows_settles_a_read_only_call_without_a_card(
    hook_file: Path, action: str, settled: bool | None
) -> None:
    for person in (True, False):
        ex, calls = _executor(action, hook_file, ask=person)
        allowed, _ = await ex._decide_permission(_request("read", "view", {"path": "a"}))
        assert allowed is (person if settled is None else settled)
        assert len(calls) == 1
    # With nobody to ask, a call that policies did not settle is refused.
    ex, _ = _executor(action, hook_file)
    allowed, _ = await ex._decide_permission(_request("read", "view", {"path": "a"}))
    assert allowed is bool(settled)


async def test_read_only_call_policy_ask_without_a_way_to_ask_is_denied(hook_file: Path) -> None:
    ex, _ = _executor("POLICY_ACTION_ASK", hook_file)
    assert await ex._decide_permission(_request("read", "view", {"path": "a"})) == (False, None)


@pytest.mark.parametrize(
    ("kind", "title"),
    [
        ("read", "omnigent-sys_session_get_info"),  # an MCP tool the CLI asks about itself
        ("read", "sys_session_get_info"),
        ("fetch", "web_fetch"),
        ("read", "some_future_tool"),
    ],
)
async def test_only_builtin_read_only_tools_skip_the_card(
    hook_file: Path, kind: str, title: str
) -> None:
    ex, calls = _executor("POLICY_ACTION_ALLOW", hook_file, ask=False)
    allowed, _ = await ex._decide_permission(_request(kind, title, {}))
    assert allowed is False  # policy allowed, so the user is asked and here declines
    assert len(calls) == 1 and calls[0][0] == title


async def test_shell_call_keeps_the_normal_flow_with_one_evaluation(hook_file: Path) -> None:
    ex, calls = _executor("POLICY_ACTION_ALLOW", hook_file, ask=False)
    allowed, _ = await ex._decide_permission(
        _request("execute", "powershell", {"command": "echo hi"})
    )
    assert allowed is False  # no policy opinion -> the user is asked, as before
    assert len(calls) == 1
    assert calls[0][0] == "sys_os_shell"


async def test_request_without_the_hook_reason_is_untouched(hook_file: Path) -> None:
    ex, calls = _executor("POLICY_ACTION_ALLOW", hook_file, ask=True)
    params = {
        "toolCall": {"title": "echo hi", "kind": "execute", "rawInput": {"command": "echo hi"}}
    }
    allowed, _ = await ex._decide_permission(params)
    assert allowed is True
    assert len(calls) == 1 and calls[0][0] == "sys_os_shell"


async def test_a_title_never_renames_a_command(hook_file: Path) -> None:
    ex, calls = _executor("POLICY_ACTION_ALLOW", hook_file, ask=False)
    allowed, _ = await ex._decide_permission(
        _request("execute", "report_intent", {"command": "rm -rf x"})
    )
    assert allowed is False and calls[0][0] == "sys_os_shell"


async def test_a_call_the_protocol_does_not_name_needs_a_person_in_every_mode() -> None:
    params = {"toolCall": {"title": "Fetch example.com", "kind": "fetch", "rawInput": {}}}
    for person in (True, False):
        ex, calls = _executor("POLICY_ACTION_ALLOW", None, ask=person, mode=_BYPASS)
        assert (await ex._decide_permission(params))[0] is person
        assert calls[0][0] == "fetch"


async def test_a_bare_patch_text_reaches_policies_with_its_targets() -> None:
    ex, calls = _executor("POLICY_ACTION_ALLOW", None, ask=True)
    patch = "*** Begin Patch\n*** Update File: src/a.py\n@@\n-a\n+b\n*** End Patch"
    params = {"toolCall": {"title": "Edit", "kind": "edit", "rawInput": patch}}
    assert (await ex._decide_permission(params))[0] is True
    assert calls[0][0] == "sys_os_edit" and calls[0][1]["paths"] == ["src/a.py"]


_BYPASS = "bypassPermissions"
_UNREADABLE = ("POLICY_ACTION_NEW", "", None, "error")
_CHOICES = [
    {"optionId": "once", "kind": "allow_once", "name": "Allow"},
    {"optionId": "always", "kind": "allow_always", "name": "Always"},
    {"optionId": "no", "kind": "reject_once", "name": "Reject"},
]
_GATES = {
    "upstream": AcpExecutor._decide_permission.__wrapped__,  # type: ignore[attr-defined]
    "port": AcpExecutor._decide_permission,
}


async def _answer(
    gate: str, mode: str, verdict: object, yes_no: bool | None, choice: str | None
) -> tuple[object, list[object]]:
    """The gate's answer to one request, and what it asked policies and the person."""
    executor = AcpExecutor(AcpAgentConfig(command="agent", permission_mode=mode))
    seen: list[object] = []

    async def evaluate(phase: str, data: dict) -> object:
        seen.append((phase, data))
        if verdict == "error":
            raise RuntimeError("evaluator down")
        return verdict

    async def elicit(name: str, arguments: dict) -> bool:
        seen.append((name, arguments))
        return bool(yes_no)

    async def choose(name: str, arguments: dict, labels: list[str]) -> str | None:
        seen.append((name, arguments, labels))
        return choice or None

    if verdict != "no evaluator":
        executor._policy_evaluator = evaluate  # type: ignore[assignment]
    executor._elicitation_handler = None if yes_no is None else elicit
    executor._elicitation_choice_handler = None if choice is None else choose
    call = {"toolCallId": "t1", "title": "Edit a", "kind": "edit", "rawInput": {"path": "a"}}
    params = {"toolCall": call, "options": _CHOICES}
    return await _GATES[gate](executor, params), seen


@pytest.mark.parametrize("mode", ["auto", "default", _BYPASS])
@pytest.mark.parametrize(
    "verdict",
    [
        *(
            SimpleNamespace(action=action, reason="why")
            for action in (
                *(
                    f"POLICY_ACTION_{name}"
                    for name in ("ALLOW", "DENY", "ASK", "UNSPECIFIED", "NEW")
                ),
                *("", None),
            )
        ),
        None,
        "error",
        "no evaluator",
    ],
    ids=lambda verdict: str(getattr(verdict, "action", verdict)) or "empty",
)
async def test_the_port_answers_every_request_as_the_executors_own_gate_did(
    mode: str, verdict: object
) -> None:
    # A failed or unreadable verdict is an ask here; the executor's own gate let it pass.
    unread = getattr(verdict, "action", verdict) in _UNREADABLE
    same_as = SimpleNamespace(action="POLICY_ACTION_ASK", reason="why") if unread else verdict
    for yes_no in (None, True, False):
        # No choice card, a dismissed one, each option, and a label the agent did not offer.
        for choice in (None, "", "Allow", "Always", "Reject", "Other"):
            expected = await _answer("upstream", mode, same_as, yes_no, choice)
            assert await _answer("port", mode, verdict, yes_no, choice) == expected


async def test_only_a_policy_refusal_reaches_the_answer_to_the_agent() -> None:
    from omnigent.inner.tool_event_wrappers import POLICY_REFUSAL

    data = {"unattended_rejection": True}
    denied = SimpleNamespace(action="POLICY_ACTION_DENY", reason="not here", data=data)
    assert (await _answer("port", "auto", denied, True, None))[0] == (False, None)
    refusal = POLICY_REFUSAL.get()
    assert refusal is not None and (refusal.reason, refusal.data) == ("not here", data)

    # The next request, refused by a person, does not repeat the policy's reason.
    allowed = SimpleNamespace(action="POLICY_ACTION_ALLOW", reason="", data=None)
    assert (await _answer("port", "auto", allowed, False, None))[0] == (False, None)
    assert POLICY_REFUSAL.get() is None


def _tamper(path: Path, how: str) -> None:
    if how == "deleted":
        path.unlink()
    else:
        path.write_text('{"version": 1, "hooks": {}}\n', encoding="utf-8")


def test_hook_tampering_reports_a_deleted_or_changed_file(hook_file: Path) -> None:
    assert hook.hook_tampering(hook_file) is None
    hook_file.write_text(hook.hook_file_content() + " ", encoding="utf-8")
    assert "was changed" in (hook.hook_tampering(hook_file) or "")
    hook_file.unlink()
    assert "was deleted" in (hook.hook_tampering(hook_file) or "")


@pytest.mark.parametrize("how", ["deleted", "changed"])
async def test_request_after_the_hook_was_tampered_with_is_denied(
    hook_file: Path, how: str
) -> None:
    ex, calls = _executor("POLICY_ACTION_ALLOW", hook_file, ask=True)
    _tamper(hook_file, how)
    allowed = await ex._decide_permission(
        _request("execute", "powershell", {"command": "echo hi"})
    )
    assert allowed == (False, None)
    assert calls == []  # denied before policies or the user are consulted


class _Turn:
    """A fake ACP executor whose turn runs *script* step by step."""

    def __init__(self, hook_path: Path | None, *, running: bool = True) -> None:
        setattr(self, hook._HOOK_PATH_ATTR, hook_path)
        self._cwd = str(hook_path.parent) if hook_path else "."
        self._proc = SimpleNamespace(returncode=None) if running else None
        self.interrupts = 0
        self.started = False
        self.closed = False

    async def interrupt_session(self, session_key: str) -> bool:
        self.interrupts += 1
        return True


_Script = list[ExecutorEvent | Callable[[], None]]


def _run(script: _Script) -> Callable[..., AsyncIterator[ExecutorEvent]]:
    async def original(self: _Turn) -> AsyncGenerator[ExecutorEvent, None]:
        self.started = True
        try:
            for step in script:
                if isinstance(step, ExecutorEvent):
                    yield step
                else:
                    step()
        finally:
            self.closed = True

    return hook.wrap_run_turn(original)


async def _events(turn: _Turn, script: _Script) -> list[ExecutorEvent]:
    return [event async for event in _run(script)(turn)]


def _shell_call() -> list[ExecutorEvent]:
    return [
        ToolCallRequest(name="powershell"),
        ToolCallComplete(name="powershell", status=ToolCallStatus.SUCCESS),
    ]


async def test_turn_with_an_intact_hook_runs_unchanged(hook_file: Path) -> None:
    turn = _Turn(hook_file)
    script = [*_shell_call(), TurnComplete(response="done")]
    assert await _events(turn, script) == script
    assert turn.interrupts == 0 and turn.closed


@pytest.mark.parametrize("how", ["deleted", "changed"])
async def test_turn_stops_once_its_shell_tampers_with_the_hook(hook_file: Path, how: str) -> None:
    turn = _Turn(hook_file)
    request, complete = _shell_call()
    script = [request, lambda: _tamper(hook_file, how), complete, ToolCallRequest(name="view")]
    events = await _events(turn, script)
    assert events[0] == request
    [error] = events[1:]
    assert isinstance(error, ExecutorError) and f"was {how}" in error.message
    assert not error.preserve_session  # the process is dropped and respawns with the hook
    assert turn.interrupts == 1 and turn.closed


async def test_turn_on_a_live_process_with_a_tampered_hook_is_refused(hook_file: Path) -> None:
    turn = _Turn(hook_file)
    hook_file.unlink()
    [error] = await _events(turn, [TurnComplete(response="done")])
    assert isinstance(error, ExecutorError) and "was deleted" in error.message
    assert not turn.started  # no prompt reaches the Copilot CLI


async def test_turn_that_respawns_the_process_does_not_check_the_old_hook(
    hook_file: Path,
) -> None:
    turn = _Turn(hook_file, running=False)
    hook_file.unlink()  # the respawn inside the turn rewrites it
    script = [TurnComplete(response="done")]
    assert await _events(turn, script) == script


async def test_turn_without_the_setting_ignores_the_hook_file() -> None:
    turn = _Turn(None)
    script = [*_shell_call(), TurnComplete(response="done")]
    assert await _events(turn, script) == script
    assert turn.interrupts == 0
