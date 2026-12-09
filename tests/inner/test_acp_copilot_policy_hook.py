"""Every Copilot CLI (ACP) tool call reaches Omnigent's TOOL_CALL policy once."""

from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from omnigent._fork import patches
from omnigent.inner import acp_copilot_policy_hook as hook
from omnigent.inner.acp_executor import AcpAgentConfig, AcpExecutor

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


def _executor(
    action: str, *, ask: bool | None = None
) -> tuple[AcpExecutor, list[tuple[str, dict]]]:
    ex = AcpExecutor(AcpAgentConfig(command="copilot --acp"))
    calls: list[tuple[str, dict]] = []

    async def evaluate(phase: str, data: dict) -> SimpleNamespace:
        calls.append((data["name"], data["arguments"]))
        return SimpleNamespace(action=action)

    async def elicit(name: str, arguments: dict) -> bool:
        return bool(ask)

    ex._policy_evaluator = evaluate  # type: ignore[assignment]
    setattr(ex, hook._ASK_ALL_ATTR, True)  # as after a spawn that set the ask-all variable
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
        ("acp_policy_all_tools", "copilot --acp", False, None),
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
    ex, calls = _executor("POLICY_ACTION_ALLOW", ask=False)
    setattr(ex, hook._ASK_ALL_ATTR, False)
    allowed, _ = await ex._decide_permission(_request("read", "view", {"path": "a.txt"}))
    assert allowed is False  # the user was asked and declined; no fast-path approval
    assert len(calls) == 1


async def test_read_only_call_allowed_by_policy_is_evaluated_once_without_a_card() -> None:
    ex, calls = _executor("POLICY_ACTION_ALLOW", ask=False)
    allowed, option = await ex._decide_permission(_request("read", "view", {"path": "a.txt"}))
    assert (allowed, option) == (True, None)
    assert calls == [("view", {"path": "a.txt"})]


async def test_read_only_call_denied_by_policy_is_blocked() -> None:
    ex, calls = _executor("POLICY_ACTION_DENY", ask=True)
    assert await ex._decide_permission(_request("read", "view", {"path": "a"})) == (False, None)
    assert len(calls) == 1


async def test_read_only_call_policy_asks_goes_to_the_user_once() -> None:
    ex, calls = _executor("POLICY_ACTION_ASK", ask=True)
    allowed, _ = await ex._decide_permission(_request("read", "view", {"path": "a"}))
    assert allowed is True and len(calls) == 1


async def test_read_only_call_policy_ask_without_a_way_to_ask_is_denied() -> None:
    ex, _ = _executor("POLICY_ACTION_ASK")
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
async def test_only_builtin_read_only_tools_skip_the_card(kind: str, title: str) -> None:
    ex, calls = _executor("POLICY_ACTION_ALLOW", ask=False)
    allowed, _ = await ex._decide_permission(_request(kind, title, {}))
    assert allowed is False  # policy allowed, so the user is asked and here declines
    assert len(calls) == 1 and calls[0][0] == title


async def test_shell_call_keeps_the_normal_flow_with_one_evaluation() -> None:
    ex, calls = _executor("POLICY_ACTION_ALLOW", ask=False)
    allowed, _ = await ex._decide_permission(
        _request("execute", "powershell", {"command": "echo hi"})
    )
    assert allowed is False  # no policy opinion -> the user is asked, as before
    assert len(calls) == 1
    assert calls[0][0] in {"powershell", "PowerShell"}


async def test_request_without_the_hook_reason_is_untouched() -> None:
    ex, calls = _executor("POLICY_ACTION_ALLOW", ask=True)
    params = {
        "toolCall": {"title": "echo hi", "kind": "execute", "rawInput": {"command": "echo hi"}}
    }
    allowed, _ = await ex._decide_permission(params)
    assert allowed is True
    assert len(calls) == 1 and calls[0][0] in {"echo hi", "PowerShell"}
