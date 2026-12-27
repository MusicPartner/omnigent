"""Watch checks on Windows, where they run in cmd.exe and there is no process group to signal."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

import httpx
import pytest

from omnigent.inner._proc import process_alive
from omnigent.runner import app as runner_app
from omnigent.runner import watch as runner_watch
from omnigent.runner.tool_dispatch import execute_tool
from omnigent.tools.builtins.watch import (
    MAX_WATCH_BASELINE_CHARS,
    MAX_WATCH_NOTE_CHARS,
    validate_watch_set_args,
)
from tests._helpers.polling import poll_until_async
from tests.runner.test_tool_dispatch_watch import (
    _FastClock,
    _unsandboxed_spec,
    _WatchPostRecorder,
)

pytestmark = [pytest.mark.windows_only, pytest.mark.asyncio]


def _python(code: str) -> str:
    return f'"{sys.executable}" -c "{code}"'


def _blocked(pid_file: Path) -> str:
    """A check that writes its process id, in one step, and then hangs."""
    return _python(
        "import os, time; from pathlib import Path; "
        f"part = Path({str(pid_file) + '.part'!r}); part.write_text(str(os.getpid())); "
        f"part.replace({str(pid_file)!r}); time.sleep(60)"
    )


async def _set_watch(
    recorder: _WatchPostRecorder,
    inbox: asyncio.Queue[dict[str, Any]],
    conversation_id: str,
    **arguments: object,
) -> dict[str, Any]:
    client = httpx.AsyncClient(transport=httpx.MockTransport(recorder), base_url="http://server")
    return json.loads(
        await execute_tool(
            tool_name="sys_watch_set",
            arguments=json.dumps({"interval_seconds": 5, **arguments}),
            conversation_id=conversation_id,
            server_client=client,
            agent_spec=_unsandboxed_spec(),
            session_inbox=inbox,
            watch_approval_checked=True,
        )
    )


async def _ended(pid: int) -> None:
    await poll_until_async(lambda: not process_alive(pid), timeout_s=5.0)


async def _gone(conversation_id: str, watch_id: str) -> None:
    await poll_until_async(
        lambda: watch_id not in runner_app._session_timers.get(conversation_id, {}),
        timeout_s=10.0,
    )


async def test_a_check_past_its_time_limit_is_stopped_with_its_children(tmp_path: Path) -> None:
    pid_file = tmp_path / "blocked.pid"
    result = await runner_watch._run_check_command(
        _blocked(pid_file), timeout_seconds=5.0, cwd=None
    )

    assert result.error is not None and "timed out" in result.error
    await _ended(int(pid_file.read_text(encoding="utf-8")))


async def test_an_expired_watch_stops_the_check_that_still_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pid_file = tmp_path / "blocked.pid"
    clock = _FastClock(monkeypatch)
    recorder = _WatchPostRecorder()
    watch = await _set_watch(
        recorder,
        asyncio.Queue(),
        "conv_watch_windows_expired",
        command=_blocked(pid_file),
        mode="on_exit_zero",
        timeout_seconds=6,
        ttl_seconds=10,
        notify_on_timeout=True,
    )
    await poll_until_async(pid_file.exists, timeout_s=5.0)
    clock.now += 20.0
    await asyncio.wait_for(recorder.post_seen.wait(), timeout=15.0)

    text = recorder.posts[0]["json"]["data"]["content"][0]["text"]
    assert f"[System: watch {watch['watch_id']} expired]" in text
    assert len(recorder.posts) == 1
    await _ended(int(pid_file.read_text(encoding="utf-8")))


async def test_a_silent_watch_expires_without_a_message(monkeypatch: pytest.MonkeyPatch) -> None:
    _FastClock(monkeypatch)
    recorder = _WatchPostRecorder()
    watch = await _set_watch(
        recorder,
        asyncio.Queue(),
        "conv_watch_windows_silent",
        command=_python("print(1)"),
        baseline="1",
        ttl_seconds=10,
        notify_on_timeout=False,
    )
    await _gone("conv_watch_windows_silent", watch["watch_id"])

    assert recorder.posts == []


async def test_a_failing_check_is_refused_or_ends_the_watch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _FastClock(monkeypatch)
    conversation_id = "conv_watch_windows_errors"
    recorder = _WatchPostRecorder()
    inbox: asyncio.Queue[dict[str, Any]] = asyncio.Queue()

    refused = await _set_watch(
        recorder, inbox, conversation_id, command=_python("import sys; sys.exit(2)")
    )
    assert "initial baseline check exited with status 2" in refused["error"]

    watch = await _set_watch(
        recorder,
        inbox,
        conversation_id,
        command=_python("import sys; sys.stderr.write('check failed'); sys.exit(2)"),
        baseline="ok",
        ttl_seconds=600,
        max_consecutive_errors=2,
    )
    await asyncio.wait_for(recorder.post_seen.wait(), timeout=15.0)
    await _gone(conversation_id, watch["watch_id"])

    text = recorder.posts[0]["json"]["data"]["content"][0]["text"]
    assert f"[System: watch {watch['watch_id']} failed]" in text
    assert "consecutive_errors=2" in text and "check failed" not in text
    assert json.loads(inbox.get_nowait()["output"])["untrusted_stderr"] == "check failed"


@pytest.mark.parametrize(
    ("arguments", "named"),
    [
        ({"interval_seconds": True}, "interval_seconds"),
        ({"interval_seconds": 1}, "interval_seconds"),
        ({"ttl_seconds": 1}, "ttl_seconds"),
        ({"ttl_seconds": 10**400}, "finite"),
        ({"interval_seconds": -(10**400)}, "finite"),
        ({"mode": "bogus"}, "mode"),
        ({"mode": "on_exit_zero", "repeat": True}, "repeat"),
        ({"baseline": "x" * (MAX_WATCH_BASELINE_CHARS + 1)}, "baseline"),
        ({"note": "n" * (MAX_WATCH_NOTE_CHARS + 1)}, "note"),
        ({"command": ""}, "command"),
        ({"command": "echo hi\x00bad"}, "NUL"),
        ({"command": "echo \ud800"}, "surrogate"),
    ],
)
async def test_a_watch_refuses_unusable_arguments(arguments: dict[str, Any], named: str) -> None:
    """Upstream's test of these also starts a lone surrogate, which Windows can."""
    refusal = validate_watch_set_args({"command": "echo hi", **arguments})
    assert isinstance(refusal, str)
    assert named in refusal


async def test_a_check_with_a_nul_reports_a_failed_launch() -> None:
    result = await runner_watch._run_check_command("echo \x00", timeout_seconds=5.0, cwd=None)
    assert result.error is not None and "failed to launch" in result.error
