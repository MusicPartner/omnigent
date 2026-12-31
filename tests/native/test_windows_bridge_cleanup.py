"""Codex bridge directories a closing codex still holds are removed once it lets go."""

from __future__ import annotations

import asyncio
import json
import logging
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from omnigent.native import windows_bridge_cleanup as cleanup
from tests._helpers.windows_reparse_points import link_directory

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


def _session_dirs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """Map bridge ids to dirs under *tmp_path*; label ``conv_1`` with the bridge ``shared``."""
    from omnigent.harnesses.codex_native import bridge as codex_bridge

    monkeypatch.setattr(
        codex_bridge, "bridge_dir_for_bridge_id", lambda bridge_id: tmp_path / bridge_id
    )
    monkeypatch.setattr(cleanup, "RETRY_SECONDS", 2.0)
    monkeypatch.setattr(cleanup, "_prune_login_keys", lambda: None)

    async def labels(*, server_client: object, session_id: str) -> dict[str, str]:
        return {codex_bridge.CODEX_NATIVE_BRIDGE_ID_LABEL_KEY: "shared"}

    return SimpleNamespace(_session_labels_for_runner_spawn=labels)


def _write_record(directory: Path, session_id: str) -> None:
    directory.mkdir(exist_ok=True)
    (directory / "state.json").write_text(json.dumps({"session_id": session_id}), encoding="utf-8")


def test_wrapper_leaves_a_labelled_dir_that_serves_the_successor_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = _session_dirs(tmp_path, monkeypatch)
    _write_record(tmp_path / "shared", "conv_successor")
    (tmp_path / "conv_1").mkdir()

    async def original(*, server_client: object, session_id: str) -> None:
        return None

    wrapped = cleanup.wrap_delete_native_bridge_dirs(original, module)
    asyncio.run(wrapped(server_client=object(), session_id="conv_1"))

    assert (tmp_path / "shared" / "state.json").exists()
    assert not (tmp_path / "conv_1").exists()


def test_wrapper_removes_a_codex_dir_whose_session_temp_is_held(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnigent.inner import codex_windows

    module = _session_dirs(tmp_path, monkeypatch)
    shared = tmp_path / "shared"
    _write_record(shared, "conv_1")
    home = shared / "codex-home"
    home.mkdir()
    codex_windows.use_session_temp({}, home)

    async def original(*, server_client: object, session_id: str) -> None:
        return None

    wrapped = cleanup.wrap_delete_native_bridge_dirs(original, module)
    try:
        asyncio.run(wrapped(server_client=object(), session_id="conv_1"))
        assert not shared.exists()
    finally:
        codex_windows.release_session_temp(home)


def test_wrapper_finishes_a_removal_that_already_lost_its_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = _session_dirs(tmp_path, monkeypatch)
    shared = tmp_path / "shared"
    _write_record(shared, "conv_1")
    (shared / "state.db").write_bytes(b"x")
    _hold_open(shared / "state.db", 0.3)

    async def original(*, server_client: object, session_id: str) -> None:
        # The upstream delete removes what it can and stops at the held file.
        (shared / "state.json").unlink()

    wrapped = cleanup.wrap_delete_native_bridge_dirs(original, module)
    asyncio.run(wrapped(server_client=object(), session_id="conv_1"))

    assert not shared.exists()


def test_wrapper_removes_the_attachment_cache_with_the_retried_bridge_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnigent.inner.native_attachments import attachment_cache_dir

    monkeypatch.setenv("OMNIGENT_DATA_DIR", str(tmp_path / "data"))
    module = _session_dirs(tmp_path, monkeypatch)
    shared = tmp_path / "shared"
    _write_record(shared, "conv_1")
    (shared / "state.db").write_bytes(b"x")
    _hold_open(shared / "state.db", 0.3)
    cache_dir = attachment_cache_dir(shared)
    cache_dir.mkdir(parents=True)
    (cache_dir / "upload.bin").write_bytes(b"x")

    async def original(*, server_client: object, session_id: str) -> None:
        # The upstream delete stops at the held file and so keeps the cache.
        (shared / "state.json").unlink()

    wrapped = cleanup.wrap_delete_native_bridge_dirs(original, module)
    asyncio.run(wrapped(server_client=object(), session_id="conv_1"))

    assert not shared.exists()
    assert not cache_dir.exists()


def test_wrapper_keeps_the_attachment_cache_behind_a_linked_bridge_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from unittest.mock import AsyncMock

    from omnigent.inner.native_attachments import attachment_cache_dir

    monkeypatch.setenv("OMNIGENT_DATA_DIR", str(tmp_path / "data"))
    module = _session_dirs(tmp_path, monkeypatch)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    cache_dir = attachment_cache_dir(elsewhere)
    cache_dir.mkdir(parents=True)
    link_directory(tmp_path / "conv_1", elsewhere)

    wrapped = cleanup.wrap_delete_native_bridge_dirs(AsyncMock(), module)
    asyncio.run(wrapped(server_client=object(), session_id="conv_1"))

    assert not (tmp_path / "conv_1").is_junction()
    assert elsewhere.is_dir() and cache_dir.is_dir()


def test_wrapper_keeps_a_dir_another_session_took_over_during_the_delete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    module = _session_dirs(tmp_path, monkeypatch)
    shared = tmp_path / "shared"
    _write_record(shared, "conv_1")

    async def original(*, server_client: object, session_id: str) -> None:
        _write_record(shared, "conv_successor")

    wrapped = cleanup.wrap_delete_native_bridge_dirs(original, module)
    with caplog.at_level(logging.WARNING, logger=cleanup.__name__):
        asyncio.run(wrapped(server_client=object(), session_id="conv_1"))

    assert (shared / "state.json").exists()
    assert caplog.records == []
