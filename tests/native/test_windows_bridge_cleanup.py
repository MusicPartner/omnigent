"""Codex bridge directories a closing codex still holds are removed once it lets go."""

from __future__ import annotations

import asyncio
import logging
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from omnigent.native import windows_bridge_cleanup as cleanup

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows file locking")


def _bridge_dir(tmp_path: Path) -> Path:
    bridge = tmp_path / "bridge"
    bridge.mkdir()
    (bridge / "state.db").write_bytes(b"x")
    return bridge


def _hold_open(path: Path, seconds: float | None) -> threading.Event:
    """Hold *path* open without share-delete; release after *seconds* (``None``: on set)."""
    release = threading.Event()
    opened = threading.Event()

    def hold() -> None:
        with open(path, "rb"):
            opened.set()
            release.wait(seconds)

    threading.Thread(target=hold, daemon=True).start()
    assert opened.wait(5)
    if seconds is not None:
        threading.Timer(seconds, release.set).start()
    return release


def test_directory_is_removed_after_the_holder_lets_go(tmp_path: Path) -> None:
    bridge = _bridge_dir(tmp_path)
    _hold_open(bridge / "state.db", 1.0)

    left = asyncio.run(cleanup.remove_with_retries([bridge], timeout=8))

    assert left == []
    assert not bridge.exists()


def test_persistent_holder_leaves_the_directory_without_raising(tmp_path: Path) -> None:
    bridge = _bridge_dir(tmp_path)
    release = _hold_open(bridge / "state.db", None)
    try:
        left = asyncio.run(cleanup.remove_with_retries([bridge], timeout=0.5))
    finally:
        release.set()

    assert left == [bridge]


def test_read_only_files_are_removed(tmp_path: Path) -> None:
    bridge = _bridge_dir(tmp_path)
    (bridge / "state.db").chmod(0o444)

    assert asyncio.run(cleanup.remove_with_retries([bridge], timeout=2)) == []
    assert not bridge.exists()


def test_a_junction_inside_the_directory_is_not_followed(tmp_path: Path) -> None:
    bridge = _bridge_dir(tmp_path)
    secrets = tmp_path / "secrets"
    secrets.mkdir()
    (secrets / "key").write_text("keep", encoding="utf-8")
    subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(bridge / "linked"), str(secrets)],
        check=True,
        capture_output=True,
    )

    assert asyncio.run(cleanup.remove_with_retries([bridge], timeout=2)) == []

    assert not bridge.exists()
    assert (secrets / "key").read_text(encoding="utf-8") == "keep"


def test_wrapper_retries_codex_dirs_and_warns_once_when_still_held(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from omnigent.harnesses.codex_native import bridge as codex_bridge

    bridge = _bridge_dir(tmp_path)
    monkeypatch.setattr(codex_bridge, "bridge_dir_for_bridge_id", lambda _id: bridge)
    monkeypatch.setattr(cleanup, "RETRY_SECONDS", 0.3)
    monkeypatch.setattr(cleanup, "_prune_login_keys", lambda: None)
    release = _hold_open(bridge / "state.db", None)

    async def original(*, server_client: object, session_id: str) -> None:
        return None

    wrapped = cleanup.wrap_delete_native_bridge_dirs(original, object())
    try:
        with caplog.at_level(logging.WARNING, logger=cleanup.__name__):
            asyncio.run(wrapped(server_client=None, session_id="conv_1"))
    finally:
        release.set()

    assert [record.levelno for record in caplog.records] == [logging.WARNING]
