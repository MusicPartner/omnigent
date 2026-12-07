"""Attachments keep their exact bytes on Windows and never follow linked folders."""

from __future__ import annotations

import os

import pytest

from omnigent.inner import native_attachments
from omnigent.process_logging import DATA_DIR_ENV_VAR
from tests.inner.test_windows_attachments import _block, _junction
from tests.inner.windows_private_job_launcher import private_test_directory

pytestmark = pytest.mark.skipif(os.name != "nt", reason="Windows attachment filesystem APIs")

# Bytes a text-mode copy would change (CRLF, lone CR, Ctrl-Z end-of-file) or cut short.
_PAYLOADS = {
    "crlf": b"line one\r\nline two\r\n\r\n",
    "lone-cr-and-lf": b"a\rb\nc\r\n",
    "ctrl-z-middle": b"head\x1atail\r\n",
    "ctrl-z-only": b"\x1a",
    "ctrl-z-end": b"\x00\x01\r\n\x1a",
    "every-byte": bytes(range(256)) * 3,
}


@pytest.fixture
def tmp_path():
    yield from private_test_directory.__wrapped__()


@pytest.fixture
def data_root(tmp_path, monkeypatch):
    root = tmp_path / "data"
    root.mkdir()
    monkeypatch.setenv(DATA_DIR_ENV_VAR, str(root))
    return root


@pytest.mark.parametrize("payload", _PAYLOADS.values(), ids=_PAYLOADS.keys())
@pytest.mark.parametrize(
    ("filename", "mime"), [("blob.bin", "application/octet-stream"), ("notes.txt", "text/plain")]
)
def test_cached_attachment_is_byte_identical(tmp_path, data_root, payload, filename, mime):
    block = _block(payload, filename)
    block["file_data"] = block["file_data"].replace("text/plain", mime, 1)
    bridge = tmp_path / "bridge"
    bridge.mkdir()
    path = native_attachments.materialize_attachment(block, bridge)
    assert path is not None
    assert path.read_bytes() == payload
    # Reuse of identical bytes returns the same leaf, still unchanged.
    assert native_attachments.materialize_attachment(block, bridge) == path
    assert path.read_bytes() == payload


def test_collision_copy_keeps_bytes_of_both_uploads(tmp_path, data_root):
    bridge = tmp_path / "bridge"
    bridge.mkdir()
    first = native_attachments.materialize_attachment(_block(b"a\r\n\x1a", "x.bin"), bridge)
    second = native_attachments.materialize_attachment(_block(b"b\r\n\x1a", "x.bin"), bridge)
    assert first is not None
    assert second is not None
    assert first != second
    assert first.read_bytes() == b"a\r\n\x1a"
    assert second.read_bytes() == b"b\r\n\x1a"


def test_cache_root_behind_a_junction_is_refused(tmp_path, monkeypatch):
    outside = tmp_path / "outside"
    outside.mkdir()
    link = tmp_path / "linked-data"
    _junction(link, outside)
    monkeypatch.setenv(DATA_DIR_ENV_VAR, str(link))
    bridge = tmp_path / "bridge"
    bridge.mkdir()
    try:
        assert native_attachments.materialize_attachment(_block(b"secret"), bridge) is None
        assert list(outside.iterdir()) == []
    finally:
        link.rmdir()


def test_cache_folder_replaced_by_a_junction_is_refused(tmp_path, data_root):
    bridge = tmp_path / "bridge"
    bridge.mkdir()
    cache = native_attachments.attachment_cache_dir(bridge)
    cache.parent.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    _junction(cache, outside)
    try:
        assert native_attachments.materialize_attachment(_block(b"secret"), bridge) is None
        assert list(outside.iterdir()) == []
    finally:
        cache.rmdir()


@pytest.mark.parametrize("filename", ["..\\..\\escape.bin", "..\\escape.bin", "C:\\escape.bin"])
def test_backslash_paths_in_the_filename_stay_inside_the_cache(tmp_path, data_root, filename):
    bridge = tmp_path / "bridge"
    bridge.mkdir()
    path = native_attachments.materialize_attachment(_block(b"data", filename), bridge)
    assert path is not None
    assert path.parent == native_attachments.attachment_cache_dir(bridge)
    assert path.name == "escape.bin"


def test_alternate_data_stream_name_is_refused(tmp_path, data_root):
    bridge = tmp_path / "bridge"
    bridge.mkdir()
    assert native_attachments.materialize_attachment(_block(b"x", "a.txt:hidden"), bridge) is None
