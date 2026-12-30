"""The mode and effort that a native Copilot terminal shows on the page."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from omnigent._fork import copilot_native_approvals, copilot_running_mode
from omnigent._fork.copilot_native_modes import Modes
from omnigent.harnesses.copilot_native import forwarder
from tests._helpers.polling import poll_until_async

_BEGAN = 1_000.0


def _record(kind: str, at: float = _BEGAN + 1, **data: str) -> str:
    timestamp = datetime.fromtimestamp(at, UTC).isoformat()
    record = {"id": f"{kind}{at}", "type": kind, "timestamp": timestamp, "data": data}
    return json.dumps(record) + "\n"


def _permission(value: str, at: float = _BEGAN + 1) -> str:
    return _record("session.permissions_changed", at, allowAllPermissionMode=value)


def _execution(value: str, at: float = _BEGAN + 1) -> str:
    return _record("session.mode_changed", at, newMode=value)


@pytest.mark.parametrize(
    ("chosen", "records", "shown"),
    [
        (Modes("assisted"), "", "assisted"),
        (Modes("manual", "plan"), "", "plan"),
        (Modes("assisted"), _permission("off"), "manual"),
        # Looser than the choice: every call still becomes a card.
        (Modes("manual"), _permission("on"), "manual"),
        (Modes("assisted"), _permission("on"), "assisted"),
        (Modes("allow-all"), _permission("on"), "allow-all"),
        # A plan with Allow all still runs commands without asking.
        (Modes("allow-all", "plan"), "", "allow-all"),
        (Modes("assisted", "autopilot"), "", "assisted+autopilot"),
        (Modes("assisted"), _execution("autopilot"), "assisted+autopilot"),
        (Modes("assisted"), _execution("plan"), "plan"),
        (Modes("manual", "plan"), _execution("interactive"), "manual"),
        (Modes("assisted"), _execution("plan") + _execution("interactive"), "assisted"),
        # An earlier launch of the same recording.
        (Modes("assisted"), _permission("off", 1.0) + _execution("plan", 1.0), "assisted"),
        (Modes("assisted"), "not json\n" + _permission("off")[:-1], "assisted"),
    ],
)
def test_the_mode_in_effect(tmp_path: Path, chosen: Modes, records: str, shown: str) -> None:
    events_file = tmp_path / "events.jsonl"
    events_file.write_text(records, encoding="utf-8")
    recorded: dict[str, str] = {}
    copilot_running_mode._read_on(events_file, 0, _BEGAN, recorded)
    assert copilot_running_mode._mode_in_effect(chosen, recorded) == shown


def test_reading_goes_on_behind_the_last_line_and_again_after_a_cut(tmp_path: Path) -> None:
    events_file = tmp_path / "events.jsonl"
    recorded: dict[str, str] = {}

    def read(start: int) -> int:
        return copilot_running_mode._read_on(events_file, start, _BEGAN, recorded)

    assert (read(0), recorded) == (0, {})  # Copilot has written nothing yet
    first = _record("session.start", 1.0, reasoningEffort="high")
    events_file.write_text(first + _execution("plan"), encoding="utf-8", newline="")
    end = read(0)
    assert recorded == {"reasoningEffort": "high", "newMode": "plan"}
    events_file.write_text(first, encoding="utf-8", newline="")
    assert read(end) == len(first)


async def test_the_page_is_told_each_change_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    events_file = tmp_path / "events.jsonl"
    sent: list[Any] = []
    answers = [httpx.Response(503)]

    def answer(request: httpx.Request) -> httpx.Response:
        sent.append((request.url.path, json.loads(request.content)))
        return answers.pop() if answers else httpx.Response(202, json={})

    monkeypatch.setattr(copilot_running_mode, "_LOOK_S", 0.005)
    monkeypatch.setattr(
        copilot_native_approvals, "hooks_of", lambda _dir: SimpleNamespace(modes=Modes("assisted"))
    )
    monkeypatch.setattr(
        "omnigent.cli_auth.open_server_client",
        lambda base_url, **_: httpx.AsyncClient(
            base_url=base_url, transport=httpx.MockTransport(answer)
        ),
    )
    connection = {"base_url": "http://server", "headers": {}, "session_id": "conv_1"}
    task = asyncio.create_task(
        copilot_running_mode.report_terminal(
            forwarder, connection, tmp_path / "bridge", events_file
        )
    )

    def event(mode: str, effort: str | None) -> tuple[str, dict[str, Any]]:
        data = {"permission_mode": mode, "reasoning_effort": effort}
        return (
            "/v1/sessions/conv_1/events",
            {"type": "external_permission_mode_change", "data": data},
        )

    try:
        # The first answer is a failure, so the same report goes again.
        await poll_until_async(lambda: len(sent) == 2)
        events_file.write_text(
            _record("session.start", reasoningEffort="low") + _execution("plan"), encoding="utf-8"
        )
        await poll_until_async(lambda: len(sent) == 3)
        await asyncio.sleep(0.05)  # custom-lint: disable=sleep-then-assert -- absence is checked
    finally:
        task.cancel()
    assert sent == [event("assisted", None)] * 2 + [event("plan", "low")]
