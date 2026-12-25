"""Deleting a native Copilot session removes its bridge folder; stopping it does not."""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from omnigent.harnesses.copilot_native import bridge, forwarder
from omnigent.inner.native_attachments import attachment_cache_dir
from omnigent.native import windows_bridge_cleanup
from tests._helpers.native_bridge import isolate_native_bridge_roots
from tests.runner.conftest import _build_app_for_spec, _runner_client
from tests.runner.native_helpers import _harness_spec

_SESSION_ID = "0f3c1b7a9d2e4c5f8a6b7c8d9e0f1a2b"


@pytest.fixture(autouse=True)
def isolated_folders(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    isolate_native_bridge_roots(tmp_path / "bridges", monkeypatch)
    monkeypatch.setattr(bridge, "_BRIDGE_ROOT", tmp_path / "bridges" / "copilot-native")
    monkeypatch.setenv("OMNIGENT_DATA_DIR", str(tmp_path / "data"))


def _fill(folder: Path) -> Path:
    """Give *folder* a token, a read position and a pasted attachment; return the attachment."""
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "bridge.json").write_text('{"token": "t"}', encoding="utf-8")
    forwarder._write_state(folder, forwarder._ForwardState(offset=1, seen_uuids=["a"]))
    attachment = attachment_cache_dir(folder) / "pasted.txt"
    attachment.parent.mkdir(parents=True)
    attachment.write_text("x", encoding="utf-8")
    return attachment


@pytest.mark.parametrize("on_windows", [False, True])
async def test_delete_removes_the_folder_and_its_attachments(
    monkeypatch: pytest.MonkeyPatch, on_windows: bool
) -> None:
    monkeypatch.setattr(windows_bridge_cleanup, "IS_WINDOWS", on_windows)
    monkeypatch.setattr(windows_bridge_cleanup, "_prune_login_keys", lambda: None)
    folder = bridge.bridge_dir_for_session_id(_SESSION_ID)
    other = bridge.bridge_dir_for_session_id("another-session")
    attachment, other_attachment = _fill(folder), _fill(other)
    app, _ = await _build_app_for_spec(_harness_spec("copilot-native"))

    async with _runner_client(app) as client:
        response = await client.delete(f"/v1/sessions/{_SESSION_ID}")

    assert response.status_code == 200, response.text
    assert not folder.exists() and not attachment.parent.exists()
    assert (other / "bridge.json").exists() and other_attachment.exists()


async def test_delete_does_not_follow_a_link_in_place_of_the_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(windows_bridge_cleanup, "_prune_login_keys", lambda: None)
    elsewhere = tmp_path / "elsewhere"
    attachment = _fill(elsewhere)
    link = bridge.bridge_dir_for_session_id(_SESSION_ID)
    link.parent.mkdir(parents=True)
    if sys.platform == "win32":
        import _winapi

        _winapi.CreateJunction(str(elsewhere), str(link))
    else:
        link.symlink_to(elsewhere, target_is_directory=True)
    app, _ = await _build_app_for_spec(_harness_spec("copilot-native"))

    async with _runner_client(app) as client:
        response = await client.delete(f"/v1/sessions/{_SESSION_ID}")

    assert response.status_code == 200, response.text
    assert not link.exists()
    assert (elsewhere / "bridge.json").exists() and attachment.exists()
    assert forwarder._read_state(elsewhere).offset == 1


async def test_stop_reports_idle_and_keeps_the_read_position(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from omnigent.runner.app import _session_event_queues_ref
    from omnigent.runner.native import orchestration

    folder = bridge.bridge_dir_for_session_id(_SESSION_ID)
    # The launch replaces a folder that others could write to.
    bridge._ensure_dir(folder)
    attachment = _fill(folder)
    killed: list[Path] = []
    monkeypatch.setattr(bridge, "kill_session", lambda target, *, timeout_s: killed.append(target))
    monkeypatch.setattr(orchestration, "_auto_create_copilot_terminal", AsyncMock())
    app, _ = await _build_app_for_spec(_harness_spec("copilot-native"))

    async with _runner_client(app) as client:
        created = await client.post(
            "/v1/sessions",
            json={"session_id": _SESSION_ID, "agent_id": "880b5afda28ad55ff74cbeb9b5fc67fb"},
        )
        assert created.status_code == 201, created.text
        stopped = await client.post(
            f"/v1/sessions/{_SESSION_ID}/events", json={"type": "stop_session"}
        )
        queue = _session_event_queues_ref[_SESSION_ID]
        events = [queue.get_nowait() for _ in range(queue.qsize())]

    assert stopped.status_code == 204, stopped.text
    assert killed == [folder]
    assert [
        event["status"]
        for event in events
        if isinstance(event, dict) and event.get("type") == "session.status"
    ] == ["idle"]
    assert forwarder._read_state(folder).offset == 1 and attachment.exists()
