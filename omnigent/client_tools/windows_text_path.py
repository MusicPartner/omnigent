"""A ``Path`` whose text reads and writes keep a file's encoding and line endings."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from omnigent.windows_text import decode_text


def text_path_class(base: type[Path]) -> type[Path]:
    """Return a ``base`` subclass with encoding-aware default ``read_text``/``write_text``.

    Calls that pass an explicit encoding behave as the standard library does. Text
    that cannot be read or saved faithfully raises :class:`OSError`, which the
    coding tools already report as an error result.
    """

    class TextPreservingPath(type(base())):  # type: ignore[misc]
        """Reads UTF-8 or cp1252 text; writes back in the file's own encoding."""

        def read_text(self, encoding: str | None = None, errors: str | None = None) -> str:
            if encoding is not None or errors is not None:
                return super().read_text(encoding, errors)
            decoded = decode_text(self.read_bytes())
            if decoded is None:
                raise OSError(f"{self} is not a text file")
            return decoded.text

        def write_text(self, data: str, *args: Any, **kwargs: Any) -> int:
            if args or kwargs:
                return super().write_text(data, *args, **kwargs)
            style = decode_text(self.read_bytes()) if self.exists() else None
            if style is None:
                text, encoding, newline = data, "utf-8", ""
            else:
                text = data.replace("\r\n", "\n")
                encoding = "utf-8-sig" if style.had_bom else style.encoding
                newline = style.newline
            try:
                text.encode(encoding)
            except UnicodeEncodeError as exc:
                raise OSError(f"Cannot save the text in {encoding}: {exc.reason}") from exc
            return super().write_text(text, encoding=encoding, newline=newline)

    return TextPreservingPath
