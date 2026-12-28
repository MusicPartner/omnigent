"""Mixed UTF-8, Windows-1252 and console OEM text handling.

Windows users keep UTF-8, cp1252 ("ANSI") and OEM-code-page (cp850 on Swedish
machines) text side by side. These helpers decode without mangling characters
such as å ä ö, never raise on undecodable input, and never invent U+FFFD in text
that is written back to a user's file.
"""

from __future__ import annotations

import base64
import codecs
import functools
import sys
from dataclasses import dataclass

UTF8_BOM = codecs.BOM_UTF8
_CP1252 = "cp1252"
_CP850 = "cp850"
_UTF8 = "utf-8"
# Fraction of C0 control bytes (other than the usual whitespace ones) tolerated in text.
_MAX_CONTROL_RATIO = 0.01
_TEXT_CONTROLS = frozenset(b"\t\n\r\f\b\x1b")
# Deleting every byte that is not a stray control byte leaves only the stray ones.
_NON_CONTROL_BYTES = bytes(byte for byte in range(256) if byte >= 0x20 or byte in _TEXT_CONTROLS)


@dataclass(frozen=True)
class DecodedText:
    """Text decoded from a file plus what is needed to write it back unchanged.

    :param text: The decoded text.
    :param encoding: ``"utf-8"``, ``"cp1252"`` or ``"cp850"``.
    :param had_bom: Whether the bytes began with a UTF-8 byte order mark.
    :param newline: The dominant line ending, ``"\\r\\n"`` or ``"\\n"``.
    """

    text: str
    encoding: str
    had_bom: bool
    newline: str


def looks_like_text(data: bytes) -> bool:
    """Return whether ``data`` has no NUL and almost no stray control bytes."""
    if b"\x00" in data:
        return False
    if not data:
        return True
    return len(data.translate(None, _NON_CONTROL_BYTES)) / len(data) <= _MAX_CONTROL_RATIO


def _dominant_newline(text: str) -> str:
    crlf = text.count("\r\n")
    lone_lf = text.count("\n") - crlf
    return "\r\n" if crlf and crlf >= lone_lf else "\n"


def decode_text(
    data: bytes, *, partial: bool = False, normalize_newlines: bool = True
) -> DecodedText | None:
    """Decode file bytes as UTF-8, else cp1252 or cp850 text; ``None`` when they are binary.

    :param data: The file bytes, e.g. ``"Räksmörgås".encode("cp1252")``.
    :param partial: ``data`` may end inside a UTF-8 character (a capped read); the
        incomplete tail is dropped instead of making the bytes look non-UTF-8.
    :param normalize_newlines: Return CRLF line endings as ``"\\n"`` (the dominant
        style is still reported in ``newline``).
    :returns: The decoded text, or ``None`` for NUL-bearing or control-heavy bytes.
    """
    if b"\x00" in data:
        return None
    had_bom = data.startswith(UTF8_BOM)
    body = data[len(UTF8_BOM) :] if had_bom else data
    try:
        text = codecs.getincrementaldecoder(_UTF8)("strict").decode(body, final=not partial)
        encoding = _UTF8
    except UnicodeDecodeError:
        had_bom = False
        if not looks_like_text(data):
            return None
        try:
            text, encoding = data.decode(_CP1252), _CP1252
        except UnicodeDecodeError:
            # The bytes cp1252 leaves undefined are letters in the Western OEM page.
            text, encoding = data.decode(_CP850), _CP850
    newline = _dominant_newline(text)
    if normalize_newlines:
        text = text.replace("\r\n", "\n")
    return DecodedText(text=text, encoding=encoding, had_bom=had_bom, newline=newline)


def decode_attachment_text(data: bytes) -> str:
    """Decode a text attachment: UTF-16 with a BOM, else as :func:`decode_text`.

    Line endings are kept. Bytes that are none of these (binary under a ``text/``
    type) fall back to UTF-8 with replacement characters, as before.
    """
    if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        try:
            return data.decode("utf-16")
        except UnicodeDecodeError:
            pass
    decoded = decode_text(data, normalize_newlines=False)
    if decoded is not None:
        return decoded.text
    return data.decode(_UTF8, errors="replace")


def utf8_text_data_uri(file_data: object) -> object:
    """Re-encode the payload of a ``data:text/...;base64,`` URI as UTF-8.

    Anything else, and a payload that is not base64, is returned unchanged.
    """
    if not isinstance(file_data, str) or not file_data.startswith("data:"):
        return file_data
    meta, _, payload = file_data.partition(",")
    if not meta.split(";")[0].replace("data:", "").startswith("text/"):
        return file_data
    try:
        text = decode_attachment_text(base64.b64decode(payload))
    except ValueError:
        return file_data
    return f"{meta},{base64.b64encode(text.encode(_UTF8)).decode('ascii')}"


def encode_text(text: str, like: DecodedText) -> bytes:
    """Encode ``text`` with the encoding, BOM and newline style of ``like``.

    :raises ValueError: When ``text`` has a character the original encoding cannot
        hold; the encoding is never changed and nothing is substituted.
    """
    body = text.replace("\r\n", "\n")
    if like.newline == "\r\n":
        body = body.replace("\n", "\r\n")
    try:
        data = body.encode(like.encoding)
    except UnicodeEncodeError as exc:
        character = body[exc.start : exc.start + 1]
        raise ValueError(
            f"Cannot save {character!r} (U+{ord(character):04X}) in this file's "
            f"{like.encoding} encoding; the file was left unchanged"
        ) from exc
    return UTF8_BOM + data if like.had_bom else data


def encode_new_text(text: str) -> bytes:
    """Encode text for a new file: UTF-8 without BOM, line endings as given."""
    try:
        return text.encode(_UTF8)
    except UnicodeEncodeError as exc:
        raise ValueError(f"Cannot save text as UTF-8: {exc.reason}") from exc


@functools.cache
def console_oem_codec() -> str | None:
    """Return the Python codec name of the console OEM code page, e.g. ``"cp850"``.

    ``None`` off Windows or when the code page has no Python codec.
    """
    if sys.platform != "win32":
        return None
    import ctypes

    page = ctypes.windll.kernel32.GetOEMCP()  # type: ignore[attr-defined]
    name = f"cp{page}"
    try:
        codecs.lookup(name)
    except LookupError:
        return None
    return name


def decode_console_output(data: bytes) -> str:
    """Decode command output: UTF-8, then the OEM code page, then cp1252.

    Never raises; the last resort is UTF-8 with replacement characters.
    """
    for encoding in (_UTF8, console_oem_codec(), _CP1252):
        if encoding is None:
            continue
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode(_UTF8, errors="replace")


# Text formats whose media type does not start with ``text/``.
_TEXT_FORMATS = tuple(
    f"data:application/{kind};"
    for kind in ("json", "x-ndjson", "x-ipynb+json", "xml", "yaml", "x-yaml", "toml", "javascript")
)


def labelled_as_text(file_data: object) -> object:
    """Label the data URI of a JSON, XML, YAML or similar attachment as plain text."""
    if isinstance(file_data, str) and file_data.startswith(_TEXT_FORMATS):
        return "data:text/plain;" + file_data.split(";", 1)[1]
    return file_data
