"""``omnigent copilot`` goes on in the new chat after ``/clear`` or ``/new`` in its terminal."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from omnigent._fork import copilot_native_clear as clear
from omnigent._fork import copilot_native_hook_watch as hook_watch
from omnigent.harnesses.copilot_native import bridge, main


@pytest.fixture(autouse=True)
def bridge_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(bridge, "_BRIDGE_ROOT", tmp_path / "bridge")
    monkeypatch.setattr(hook_watch, "_LOOK_S", 0.005)


def _with_terminal(session_id: str) -> Path:
    folder = bridge.bridge_dir_for_session_id(session_id)
    folder.mkdir(parents=True)
    return folder


async def test_the_command_line_waits_for_the_new_chats_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    folder = _with_terminal("conv_old")
    assert await hook_watch.continued_chat("conv_old") is None  # a person left the terminal

    ended: list[bool] = []

    async def end() -> None:
        ended.append(True)

    monkeypatch.setitem(
        hook_watch._terminals, folder, hook_watch._Terminal(lambda: not ended, end)
    )
    assert (await clear.release_terminal("conv_old")).status_code == 200
    waiting = asyncio.create_task(hook_watch.continued_chat("conv_old"))
    done, _ = await asyncio.wait({waiting}, timeout=0.05)
    assert ended and not done
    await clear.name_new_chat("conv_old", "conv_new")
    assert await asyncio.wait_for(waiting, 5) == "conv_new"

    # The old chat's next terminal starts without it.
    hook_watch.watch_from(folder, folder)
    assert await hook_watch.continued_chat("conv_old") is None


async def test_a_move_that_never_ends_lets_the_person_go(monkeypatch: pytest.MonkeyPatch) -> None:
    folder = _with_terminal("conv_old")
    (folder / hook_watch.CONTINUED_FILE).touch()
    monkeypatch.setattr(hook_watch, "_MOVE_S", 0.02)
    assert await hook_watch.continued_chat("conv_old") is None


def test_the_person_sees_each_new_chat_in_the_same_window(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    for chat in ("conv_first", "conv_second"):
        _with_terminal(chat)
    prepared: list[tuple[str | None, tuple[str, ...]]] = []
    shown: list[str] = []
    # Where each terminal that ends goes on: a mode changed on the page starts the same chat.
    goes_on = iter(["conv_second", "conv_second", None])

    async def prepare(*, session_id: str | None, copilot_args: Any, **_: Any) -> Any:
        prepared.append((session_id, copilot_args))
        chat = session_id or "conv_first"
        hook_watch.watch_from(bridge.bridge_dir_for_session_id(chat), tmp_path)
        return SimpleNamespace(session_id=chat, cold_resumed=False)

    async def attach(terminal: Any) -> None:
        shown.append(terminal.session_id)
        if chat := next(goes_on):
            await clear.name_new_chat(terminal.session_id, chat)

    monkeypatch.setattr(main, "_prepare_copilot_terminal_via_daemon", prepare)
    monkeypatch.setattr(main, "_attach_terminal_resource", attach)
    monkeypatch.setattr("omnigent.cli._ensure_host_daemon", lambda _url: None)
    monkeypatch.setattr("omnigent.chat._bundle_agent", lambda _path: b"")
    monkeypatch.setattr("omnigent.chat._remote_headers", lambda **_: {})
    monkeypatch.setattr(
        "omnigent.host.identity.load_or_create_host_identity",
        lambda: SimpleNamespace(host_id="host"),
    )

    main._run_with_remote_server(
        "http://server",
        tmp_path / "spec.yaml",
        session_id=None,
        resume_picker=False,
        copilot_args=("--no-color",),
    )

    assert shown == ["conv_first", "conv_second", "conv_second"]
    assert prepared == [(None, ("--no-color",)), ("conv_second", ()), ("conv_second", ())]
    said = capsys.readouterr().err
    assert said.count("goes on in a new chat, conv_second") == 1
    assert said.count("starts again in the mode chosen on the page") == 1
    # The hint at the end names the chat that the person was in last.
    assert "conv_second" in said.splitlines()[-1]
