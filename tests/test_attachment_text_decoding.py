"""Text attachments decode as UTF-8, cp1252 or UTF-16 instead of showing U+FFFD."""

from __future__ import annotations

import base64

import pytest

from omnigent.inner import acp_executor, goose_executor
from omnigent.windows_text import decode_attachment_text

SWEDISH = "Räksmörgås åäö ÅÄÖ"


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        (SWEDISH.encode(), SWEDISH),
        (b"\xef\xbb\xbf" + SWEDISH.encode(), SWEDISH),
        (SWEDISH.encode("cp1252"), SWEDISH),
        (SWEDISH.encode("utf-16"), SWEDISH),
        (b"\xfe\xff" + SWEDISH.encode("utf-16-be"), SWEDISH),
        (b"a\r\nb\r\n", "a\r\nb\r\n"),
        (b"", ""),
    ],
)
def test_decode_attachment_text(data: bytes, expected: str) -> None:
    assert decode_attachment_text(data) == expected


def test_binary_bytes_fall_back_to_replacement() -> None:
    assert decode_attachment_text(b"ab\x00\xff\xfecd") == "ab\x00��cd"


def test_odd_length_utf16_with_bom_does_not_raise() -> None:
    assert isinstance(decode_attachment_text(b"\xff\xfeA\x00B"), str)


@pytest.mark.parametrize("module", [acp_executor, goose_executor])
def test_executor_data_uri_decodes_cp1252(module: object) -> None:
    payload = base64.b64encode(SWEDISH.encode("cp1252")).decode()
    assert module._inline_text_file_data(f"data:text/plain;base64,{payload}") == SWEDISH


def test_codex_bridge_state_lock_is_registered_and_upstream_pinned() -> None:
    from omnigent._fork import patches
    from omnigent.harnesses.codex_native import bridge

    key = "omnigent.harnesses.codex_native.bridge:_bridge_state_lock"
    assert key in {patch.key for patch in patches.PATCHES}
    original = getattr(
        bridge._bridge_state_lock, patches._ORIGINAL_ATTR, bridge._bridge_state_lock
    )
    assert original is not bridge._bridge_state_lock
    assert patches.fingerprint(original) == "58fcd5a91fe87a32"
