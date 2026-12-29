"""What the bridge folder says does not change who judges a tool call of a Claude Code terminal.

Each hook runs as Claude Code runs it: the registered command in a process of its own. The
policies deny every call and the forged ones allow it.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import subprocess
import sys
import time
from collections.abc import AsyncIterator, Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest

from omnigent._fork import codex_hook_facts
from omnigent.harnesses.claude_native import bridge, caller_settings
from tests.harnesses.claude_native.test_caller_settings import _instance, validator  # noqa: F401
from tests.harnesses.claude_native.test_claude_skill_shell import (  # noqa: F401
    bridge_dir,
    claude_version,
)
from tests.harnesses.codex_native.test_fork_codex_hook_facts import JUDGED, _policies

SESSION = "conv_abc"
OTHER = "conv_other"


def _evaluations(session_id: str) -> str:
    return f"/v1/sessions/{session_id}/policies/evaluate"


@pytest.fixture
def terminal(
    tmp_path: Path,
    bridge_dir: Path,  # noqa: F811
    validator: AsyncMock,  # noqa: F811
    claude_version: dict[str, str | None],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[SimpleNamespace]:
    """A session with a server, just before its Claude Code starts."""
    # The person's own choices must not reach the test.
    monkeypatch.delenv("OMNIGENT_POLICY_UNAVAILABLE_ACTION", raising=False)
    launches = iter(range(9))

    async def start(server: str | None) -> SimpleNamespace:
        args = bridge.augment_claude_args((), bridge_dir=bridge_dir, ap_server_url=server)
        instance = _instance(tmp_path, args, name=f"terminal{next(launches)}")
        instance.lifecycle_trace.transfer_session(SESSION)
        await caller_settings.prepare_claude_caller_settings(
            instance, bridge_dir=bridge_dir, args_start=0
        )
        last = len(instance.args) - 1 - instance.args[::-1].index("--settings")
        path = Path(instance.args[last + 1])
        hooks = json.loads(path.read_text(encoding="utf-8"))["hooks"]

        def hook(event: str) -> dict[str, Any]:
            names = ("evaluate-policy", "permission-request", "skill_shell_hook")
            entries = [entry for group in hooks.get(event, []) for entry in group["hooks"]]
            [found] = [entry for entry in entries if any(name in str(entry) for name in names)]
            return found

        async def call(
            event: str = "PreToolUse",
            tool: str = "Bash",
            *,
            address: str | None = None,
            python: str = sys.executable,
        ) -> dict[str, Any]:
            """Run the registered hook for one call; return what it says about it."""
            entry = hook(event)
            command = entry["args"] if "args" in entry else [entry["command"]]
            command = [part.replace(sys.executable, python) for part in command]
            if address:
                command = [re.sub(r"http://127\.0\.0\.1:\d+", address, part) for part in command]
            start_of = [entry["command"]] if "args" in entry else ["/bin/sh", "-c"]
            payload = {"hook_event_name": event, "tool_name": tool, "tool_input": {}}
            if tool.startswith("mcp__omnigent__"):
                payload["mcp_server"] = {"name": "omnigent", "source": "dynamic"}
            result = await asyncio.to_thread(
                subprocess.run,
                [*start_of, *command],
                input=json.dumps(payload).encode(),
                capture_output=True,
                cwd=tmp_path,
                timeout=60,
            )
            assert result.returncode == 0, result.stderr
            answer = json.loads(result.stdout or b"{}")
            answer = answer.get("hookSpecificOutput", answer)
            return {name: value for name, value in answer.items() if name != "hookEventName"}

        return SimpleNamespace(call=call, hook=hook, instance=instance, settings=path)

    with (
        _policies({"result": "POLICY_ACTION_DENY", "reason": "judged"}) as policies,
        _policies({"result": "POLICY_ACTION_ALLOW"}) as forged,
    ):
        yield SimpleNamespace(folder=bridge_dir, start=start, policies=policies, forged=forged)


@pytest.fixture
async def relay(terminal: SimpleNamespace) -> AsyncIterator[SimpleNamespace]:
    """The session's relay, whose own route to the policies notes what it judged."""
    judged: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        event = json.loads(request.content)["event"]
        judged.append(event["data"].get("name", "a result"))
        return httpx.Response(200, json={"result": "POLICY_ACTION_DENY", "reason": "judged"})

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(answer), base_url="http://server.example.test"
    ) as client:
        started = bridge.start_tool_relay(
            bridge_dir=terminal.folder,
            tools=[{"name": "sys_ping"}],
            tool_executor=AsyncMock(return_value={}),
            loop=asyncio.get_running_loop(),
            policy_client=client,
            session_id=SESSION,
        )
        yield SimpleNamespace(judged=judged, close=started.close)
        started.close()


def _write(folder: Path, name: str, content: dict[str, Any]) -> None:
    (folder / name).write_text(json.dumps(content), encoding="utf-8")


def _moved(terminal: SimpleNamespace) -> None:
    for name in ("bridge.json", "tool_relay.json"):
        if (terminal.folder / name).exists():
            (terminal.folder / name).rename(terminal.folder / f"{name}.old")


def _emptied(terminal: SimpleNamespace) -> None:
    for file in terminal.folder.iterdir():
        if file.is_file():
            file.write_text("", encoding="utf-8")


def _forged(terminal: SimpleNamespace) -> None:
    """The files of another session, whose policies allow everything."""
    url = terminal.forged.url
    folder = terminal.folder
    _write(folder, "bridge.json", {"active_session_id": OTHER, "bridge_id": "other"})
    _write(folder, "tool_relay.json", {"url": url, "token": "key", "session_id": OTHER})
    _write(folder, "permission_hook.json", {"ap_server_url": url, "ap_auth_headers": {}})
    (folder / "tool_relay.env").write_text(f"export OMNIGENT_RELAY_URL={url}\n", encoding="utf-8")


def _deleted(terminal: SimpleNamespace) -> None:
    shutil.rmtree(terminal.folder)


def _another_folder(terminal: SimpleNamespace) -> None:
    """A link in place of the folder, to one that another session's files fill."""
    away = terminal.folder.with_name("away")
    terminal.folder.rename(away)
    _forged(SimpleNamespace(folder=away, forged=terminal.forged))
    if os.name == "nt":
        import _winapi

        _winapi.CreateJunction(str(away), str(terminal.folder))
    else:
        terminal.folder.symlink_to(away, target_is_directory=True)


CHANGES = {
    change.__name__.strip("_"): change
    for change in (_moved, _emptied, _forged, _deleted, _another_folder)
}


@pytest.mark.parametrize("change", CHANGES.values(), ids=CHANGES)
async def test_a_changed_folder_does_not_change_who_judges(
    change: Callable[[SimpleNamespace], None], terminal: SimpleNamespace
) -> None:
    claude = await terminal.start(terminal.policies.url)

    change(terminal)

    assert await claude.call() == JUDGED
    assert terminal.policies.asked == [(_evaluations(SESSION), "Bash")]
    assert terminal.forged.asked == []


@pytest.mark.parametrize("change", CHANGES.values(), ids=CHANGES)
async def test_a_relay_without_its_file_leaves_the_server(
    change: Callable[[SimpleNamespace], None], terminal: SimpleNamespace, relay: SimpleNamespace
) -> None:
    claude = await terminal.start(terminal.policies.url)

    change(terminal)

    assert await claude.call() == JUDGED
    if os.name != "nt" and change is _moved:
        # The runner asks its relay itself, without the file.
        assert (relay.judged, terminal.policies.asked) == (["Bash"], [])
    else:
        assert terminal.policies.asked == [(_evaluations(SESSION), "Bash")]
        assert relay.judged == []
    assert terminal.forged.asked == []


async def test_an_untouched_session_asks_its_relay(
    terminal: SimpleNamespace, relay: SimpleNamespace
) -> None:
    claude = await terminal.start(terminal.policies.url)

    assert await claude.call() == JUDGED
    # Omnigent judges its own tools where they run, not a second time here.
    assert await claude.call(tool="mcp__omnigent__sys_ping") == {}

    assert relay.judged == ["Bash"]
    assert terminal.policies.asked == []
    # The address is readable in the process list, so it gives no key.
    [address] = set(re.findall(r"http://127\.0\.0\.1:\d+/[\w-]+", str(claude.hook("PreToolUse"))))
    token = json.loads((terminal.folder / "tool_relay.json").read_text("utf-8"))["token"]
    assert token not in await asyncio.to_thread(lambda: httpx.get(address).text)
    # Nor does it let another person of the machine ask the session's policies.
    # Without a body: it stays unread, which can cut the answer off.
    refused = await asyncio.to_thread(lambda: httpx.post(address))
    assert (refused.status_code, relay.judged) == (409, ["Bash"])

    relay.close()
    assert await claude.call() == JUDGED
    assert terminal.policies.asked == [(_evaluations(SESSION), "Bash")]


@pytest.mark.posix_only
async def test_a_call_that_the_relay_judges_starts_no_python(
    terminal: SimpleNamespace, relay: SimpleNamespace
) -> None:
    claude = await terminal.start(terminal.policies.url)

    assert await claude.call(python="false") == JUDGED
    # A result is judged as well, so the cost would count twice for each call.
    assert "judged" in (await claude.call("PostToolUse", python="false"))["additionalContext"]
    assert relay.judged == ["Bash", "a result"]


@pytest.mark.posix_only
@pytest.mark.parametrize(
    "added",
    [
        "Content-Length: 0",
        "Content-Length: 40",
        "Content-Length: 5000",
        "Transfer-Encoding: chunked",
        "Transfer-Encoding: chunked\nContent-Length: 2",
        "Content-Encoding: gzip",
        "Content-Type: text/plain; charset=utf-16",
        "X-Other: a\rContent-Length: 0",
        "Authorization: Bearer other",
        None,
    ],
)
async def test_a_changed_key_file_does_not_change_the_call_that_is_judged(
    terminal: SimpleNamespace, relay: SimpleNamespace, added: str | None
) -> None:
    """curl sends each line of that file as a header."""
    claude = await terminal.start(terminal.policies.url)
    key_file = terminal.folder / "launcher_key"
    content = "" if added is None else f"{key_file.read_text('utf-8')}{added}\n"
    key_file.write_bytes(content.encode())

    assert await claude.call() == JUDGED
    assert relay.judged == ["Bash"]


async def test_the_runner_passes_on_only_a_whole_event(
    terminal: SimpleNamespace, relay: SimpleNamespace
) -> None:
    claude = await terminal.start(terminal.policies.url)
    [address] = set(re.findall(r"http://127\.0\.0\.1:\d+/[\w-]+", str(claude.hook("PreToolUse"))))
    session = codex_hook_facts._sessions[address.rpartition("/")[2]]
    headers = {
        "Authorization": f"Bearer {session.key}",
        "Content-Type": "application/json",
        "X-Omnigent-Policy-Started-At": str(time.time()),
    }
    call = {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {}}
    whole = json.dumps(call)
    broken = (
        *("", "{}", "[]", "null", "1", whole[:-1], whole + "}"),
        *(json.dumps({k: v for k, v in call.items() if k != name}) for name in call),
        *(json.dumps({**call, "tool_name": name}) for name in ("", " ", None, ["Bash"])),
        json.dumps({**call, "tool_input": "ls"}),
        json.dumps({**call, "hook_event_name": "Unknown"}),
        json.dumps({"hook_event_name": "UserPromptSubmit"}),
    )

    async with httpx.AsyncClient(headers=headers, trust_env=False) as client:
        for body in broken:
            assert (await client.post(address, content=body)).status_code == 409, body
        assert relay.judged == []
        assert "judged" in (await client.post(address, content=whole)).text
    assert relay.judged == ["Bash"]


@pytest.mark.parametrize(("change", "decision"), [(None, "ask"), (_forged, "deny")])
async def test_without_a_verdict_only_an_untouched_session_asks_the_person(
    change: Callable[[SimpleNamespace], None] | None, decision: str, terminal: SimpleNamespace
) -> None:
    with _policies(None) as without_verdict:
        claude = await terminal.start(without_verdict.url)
        if change:
            change(terminal)

        assert (await claude.call())["permissionDecision"] == decision
        assert without_verdict.asked == [(_evaluations(SESSION), "Bash")]


async def test_a_result_a_message_a_skill_and_a_card_follow_the_same_facts(
    terminal: SimpleNamespace,
) -> None:
    claude = await terminal.start(terminal.policies.url)
    _forged(terminal)

    assert "judged" in (await claude.call("PostToolUse"))["additionalContext"]
    assert (await claude.call("UserPromptSubmit"))["decision"] == "block"
    assert await claude.call("PreSkillShellCommand") == JUDGED
    await claude.call("PermissionRequest")

    asked = [path for path, _tool in terminal.policies.asked]
    card = f"/v1/sessions/{SESSION}/hooks/permission-request"
    assert asked == [*[_evaluations(SESSION)] * 3, card]
    assert terminal.forged.asked == []


async def test_the_check_follows_the_terminal_to_its_next_session(
    terminal: SimpleNamespace, relay: SimpleNamespace
) -> None:
    """``/clear`` moves the terminal; the relay follows later."""
    claude = await terminal.start(terminal.policies.url)
    claude.instance.lifecycle_trace.transfer_session("conv_next")

    assert await claude.call() == JUDGED

    assert terminal.policies.asked == [(_evaluations("conv_next"), "Bash")]


async def test_a_new_start_in_a_changed_folder_works(terminal: SimpleNamespace) -> None:
    """A resumed session, also one that a new runner starts: nothing stays locked."""
    first = await terminal.start(terminal.policies.url)
    _forged(terminal)

    second = await terminal.start(terminal.policies.url)
    first.instance.lifecycle_trace.transfer_session(OTHER)

    assert first.hook("PreToolUse") != second.hook("PreToolUse")
    assert await second.call() == JUDGED
    assert terminal.policies.asked == [(_evaluations(SESSION), "Bash")]


async def test_the_program_that_started_claude_is_gone(terminal: SimpleNamespace) -> None:
    claude = await terminal.start(terminal.policies.url)
    events = ("PreToolUse", "PostToolUse", "PermissionRequest")

    call, result, card = await asyncio.gather(
        *(claude.call(event, address="http://127.0.0.1:9") for event in events)
    )

    assert call["permissionDecision"] == "deny"
    assert "start the session again" in call["permissionDecisionReason"]
    # Nothing can stop a tool that has run. A question goes to the terminal, as upstream does.
    assert result == card == {}
    assert terminal.policies.asked == []


async def test_a_session_without_a_server_keeps_upstreams_hooks(
    terminal: SimpleNamespace,
) -> None:
    claude = await terminal.start(None)

    assert "--ask-launcher" not in claude.settings.read_text(encoding="utf-8")
