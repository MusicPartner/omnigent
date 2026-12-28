"""Text attachments decode as UTF-8, cp1252 or UTF-16 instead of showing U+FFFD."""

from __future__ import annotations

import base64
import re

import pytest

from omnigent.inner import acp_executor, codex_executor, goose_executor
from omnigent.inner.native_attachments import UNRESOLVED_ATTACHMENT_MARKER_PATTERN
from omnigent.windows_text import decode_attachment_text, utf8_text_data_uri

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


def _decoded_in_place(uri: str) -> str:
    """The text an executor that decodes the payload itself inlines."""
    try:
        meta, payload = uri.split(",", 1)
        if not meta.split(";")[0].replace("data:", "").startswith("text/"):
            return ""
        return decode_attachment_text(base64.b64decode(payload))
    except ValueError:
        return ""


def _uri(data: bytes, meta: str = "data:text/plain;base64") -> str:
    return f"{meta},{base64.b64encode(data).decode()}"


@pytest.mark.parametrize(
    "uri",
    [
        _uri(SWEDISH.encode()),
        _uri(b"\xef\xbb\xbf" + SWEDISH.encode()),
        _uri(b"\xef\xbb\xbf\xef\xbb\xbftwice"),
        _uri(SWEDISH.encode("cp1252"), "data:text/csv;charset=windows-1252;base64"),
        _uri(SWEDISH.encode("utf-16")),
        _uri(b"\xff\xfeA\x00B"),
        _uri(b"ab\x00\xff\xfecd"),
        _uri(b"a\r\nb\r\n"),
        _uri(b""),
        _uri(b"\x89PNG", "data:image/png;base64"),
        "data:text/plain;base64,not base64!",
        "data:text/plain;base64,å",
        "data:text/plain",
        "data:",
    ],
)
def test_patched_executors_inline_the_text_the_decoder_returns(uri: str) -> None:
    expected = _decoded_in_place(uri)
    assert acp_executor._inline_text_file_data(uri) == expected
    block = {"type": "input_file", "filename": "a.txt", "file_data": uri}
    before = dict(block)
    items = codex_executor._to_codex_input_items([{"type": "input_text", "text": "q"}, block])
    unread = "[Attachment a.txt could not be loaded]" if uri.partition(",")[2] else ""
    assert items == [{"type": "text", "text": text} for text in ("q", expected or unread) if text]
    assert block == before


@pytest.mark.parametrize("new_thread", [True, False])
@pytest.mark.parametrize(
    ("name", "kind", "shown"),
    [
        ("data.json", "json", SWEDISH),
        ("app.js", "javascript", SWEDISH),
        ("report.pdf", "pdf", "[Attachment report.pdf could not be loaded]"),
    ],
)
def test_no_attachment_disappears_on_its_way_to_codex(
    name: str, kind: str, shown: str, new_thread: bool
) -> None:
    uri = _uri(SWEDISH.encode(), f"data:application/{kind};base64")
    file = {"type": "input_file", "filename": name, "file_data": uri}
    messages = [{"role": "user", "content": "hi"}, {"role": "user", "content": [file]}]
    prompt = codex_executor._prompt_for_turn(
        messages, is_new_thread=new_thread, after_interrupt=False, inline_images_only=False
    )
    assert {"type": "text", "text": shown} in codex_executor._to_codex_input_items(prompt)


_LIMIT = 1 << 20


def _too_long(name: str) -> str:
    reason = f"(Codex takes at most {_LIMIT} characters in one message)"
    return f"[Attachment {name} {reason} could not be loaded]"


@pytest.mark.parametrize("new_thread", [True, False])
@pytest.mark.parametrize(
    ("sizes", "left_out"),
    [
        ({"a.json": _LIMIT + 1}, {"a.json"}),
        ({"a.json": _LIMIT // 2, "b.json": _LIMIT // 2 + 1, "c.json": 9}, {"b.json"}),
        ({"a.json": _LIMIT - 2}, set()),
    ],
)
def test_files_too_long_for_codex_are_named_with_the_reason(
    sizes: dict[str, int], left_out: set[str], new_thread: bool
) -> None:
    files = [
        {
            "type": "input_file",
            "filename": name,
            "file_data": _uri(b"x" * size, "data:application/json;base64"),
        }
        for name, size in sizes.items()
    ]
    messages = [{"role": "user", "content": [{"type": "input_text", "text": "hi"}, *files]}]
    prompt = codex_executor._prompt_for_turn(
        messages, is_new_thread=new_thread, after_interrupt=False, inline_images_only=False
    )

    texts = [item["text"] for item in codex_executor._to_codex_input_items(prompt)]

    shown = [_too_long(name) if name in left_out else "x" * size for name, size in sizes.items()]
    assert texts[-len(sizes) :] == shown
    assert sum(map(len, texts)) <= _LIMIT
    assert all(re.fullmatch(UNRESOLVED_ATTACHMENT_MARKER_PATTERN, _too_long(n)) for n in left_out)


@pytest.mark.parametrize("value", ["plain å", "", None, 123])
def test_attachment_values_that_are_no_data_uri_reach_the_executor_unchanged(
    value: object,
) -> None:
    assert utf8_text_data_uri(value) is value
