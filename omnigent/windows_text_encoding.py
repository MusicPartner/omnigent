"""Text defaults that survive a cp1252 Windows locale and Notepad's UTF-8 BOM.

Config formats (TOML, YAML, JSON) are UTF-8 by specification, so reads decode them as
UTF-8 (BOM tolerated) and fall back to cp1252 for files an older tool saved in the
ANSI code page. Writes use UTF-8. Python's UTF-8 mode already does this for everything
except the BOM, so these helpers only matter in a process that did not start in it.
"""

from __future__ import annotations

import io
import os
from pathlib import Path
from typing import Any

_LEGACY_ENCODING = "cp1252"
# Bound at import: a test or caller replacing builtins.open must not capture these reads.
_open_file = io.open


def decode_user_text(data: bytes) -> str:
    """Decode user-authored text: UTF-8 (BOM dropped), else the Windows ANSI code page."""
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode(_LEGACY_ENCODING, errors="replace")


def read_text_file(path: Path) -> str:
    """Read like ``Path.read_text`` (universal newlines) with :func:`decode_user_text`."""
    text = decode_user_text(path.read_bytes())
    return text.replace(chr(13) + chr(10), chr(10)).replace(chr(13), chr(10))


def _detect_encoding(file: Any) -> str:
    """Return ``utf-8-sig`` when the file is UTF-8 (BOM or not), else the ANSI code page."""
    with _open_file(file, "rb") as stream:
        data = stream.read()
    try:
        data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return _LEGACY_ENCODING
    return "utf-8-sig"


def _is_plain_read(mode: str) -> bool:
    return "b" not in mode and not any(flag in mode for flag in "wax+")


def open_text(file: Any, mode: str = "r", *args: Any, **kwargs: Any) -> Any:
    """Drop-in ``open`` that defaults text files to UTF-8 (reads: BOM-safe with fallback)."""
    arguments = list(args)
    encoding = kwargs.get("encoding", arguments[1] if len(arguments) > 1 else None)
    if "b" in mode or encoding is not None or isinstance(file, int):
        return _open_file(file, mode, *args, **kwargs)
    if _is_plain_read(mode):
        # A real text file (name, fileno, seek work) in the detected encoding.
        return _open_file(
            file, mode, encoding=_detect_encoding(file), newline=kwargs.get("newline")
        )
    if len(arguments) > 1:
        arguments[1] = "utf-8"
    else:
        kwargs["encoding"] = "utf-8"
    return _open_file(file, mode, *arguments, **kwargs)


def git_text_run(arguments: list[str], cwd: str, timeout: float) -> Any:
    """Run git with UTF-8 output, so paths such as ``Räksmörgås`` survive any locale."""
    import subprocess

    return subprocess.run(
        ["git", *arguments],
        cwd=cwd,
        env={**os.environ, "LC_ALL": "C", "GIT_TERMINAL_PROMPT": "0"},
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=False,
    )
