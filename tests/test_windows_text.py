"""Mixed UTF-8, cp1252 and OEM text decoding and re-encoding."""

from __future__ import annotations

import pytest

from omnigent import windows_text
from omnigent.windows_text import (
    DecodedText,
    decode_console_output,
    decode_text,
    encode_new_text,
    encode_text,
)

SWEDISH = "Räksmörgås åäö ÅÄÖ"
REPLACEMENT = chr(0xFFFD)


def test_utf8_roundtrip() -> None:
    decoded = decode_text(f"{SWEDISH}\nline2\n".encode())
    assert decoded == DecodedText(f"{SWEDISH}\nline2\n", "utf-8", False, "\n")
    assert encode_text(decoded.text, decoded) == f"{SWEDISH}\nline2\n".encode()


def test_utf8_bom_is_stripped_and_restored() -> None:
    raw = b"\xef\xbb\xbf" + SWEDISH.encode()
    decoded = decode_text(raw)
    assert decoded is not None
    assert (decoded.text, decoded.had_bom) == (SWEDISH, True)
    assert encode_text(decoded.text, decoded) == raw


def test_cp1252_is_text_not_replacement_characters() -> None:
    raw = f"{SWEDISH}\r\nrad2\r\n".encode("cp1252")
    decoded = decode_text(raw)
    assert decoded is not None
    assert decoded.encoding == "cp1252"
    assert decoded.text == f"{SWEDISH}\nrad2\n"
    assert decoded.newline == "\r\n"
    edited = decoded.text.replace("rad2", "rad3")
    assert encode_text(edited, decoded) == raw.replace(b"rad2", b"rad3")


def test_newlines_can_be_kept_as_found() -> None:
    decoded = decode_text(b"a\r\nb\r\n", normalize_newlines=False)
    assert decoded is not None
    assert decoded.text == "a\r\nb\r\n"


def test_dominant_newline_prefers_lf_when_it_outnumbers_crlf() -> None:
    decoded = decode_text(b"a\r\nb\nc\nd\n")
    assert decoded is not None
    assert decoded.newline == "\n"


@pytest.mark.parametrize(
    "raw",
    [b"\x00\x01binary", b"abc\x00", b"\x81\xe5abc", b"\x01\x02\x03\x04abc\xe5"],
)
def test_binary_is_not_text(raw: bytes) -> None:
    assert decode_text(raw) is None


def test_partial_utf8_tail_is_dropped_not_treated_as_cp1252() -> None:
    decoded = decode_text(SWEDISH.encode()[:-1], partial=True)
    assert decoded is not None
    assert decoded.encoding == "utf-8"
    assert decoded.text == SWEDISH[:-1]


def test_unencodable_text_raises_instead_of_substituting() -> None:
    like = DecodedText("", "cp1252", False, "\n")
    with pytest.raises(ValueError, match="U\\+4E2D"):
        encode_text(chr(0x4E2D), like)
    with pytest.raises(ValueError):
        encode_new_text(chr(0xDCFF))


def test_console_output_tries_utf8_then_oem_then_cp1252(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(windows_text, "console_oem_codec", lambda: "cp850")
    assert decode_console_output(b"R\x84ksm\x94rg\x86s.txt") == "Räksmörgås.txt"
    assert decode_console_output(b"\x8fsa.txt") == "Åsa.txt"
    assert decode_console_output("Räksmörgås".encode()) == "Räksmörgås"
    monkeypatch.setattr(windows_text, "console_oem_codec", lambda: None)
    assert decode_console_output(b"R\xe4ksm\xf6rg\xe5s") == "Räksmörgås"


def test_console_output_never_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(windows_text, "console_oem_codec", lambda: None)
    assert decode_console_output(b"ok \x81\x8d") == "ok " + REPLACEMENT * 2
