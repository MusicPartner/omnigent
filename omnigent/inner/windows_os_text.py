"""Encoding-preserving file tools and console-aware command output for ``os_env``.

Replaces the UTF-8-only file operations so cp1252 files stay text, and edits keep a
file's encoding, BOM and line endings. Command output is decoded as UTF-8, the
console OEM code page, then cp1252 instead of the helper's locale.

The caller rejects paths resolving outside the allowed roots at check time.
Resolved reads and writes use handle-relative opens to refuse new redirects.
"""

from __future__ import annotations

import contextlib
import contextvars
import functools
import os
import subprocess
from collections.abc import Awaitable, Callable, Iterator
from pathlib import Path
from types import ModuleType
from typing import Any, BinaryIO

from omnigent._platform import IS_WINDOWS
from omnigent.windows_reparse import GENERIC_READ, GENERIC_WRITE, LinkComponentError, open_resolved
from omnigent.windows_text import (
    decode_console_output,
    decode_text,
    encode_new_text,
    encode_text,
)

_CREATE_NO_WINDOW = int(getattr(subprocess, "CREATE_NO_WINDOW", 0))
_NO_WINDOW: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "omnigent_run_isolated_no_window", default=False
)


def make_is_binary_file(module: ModuleType) -> Callable[[Path], bool]:
    """Return ``_is_binary_file`` that treats UTF-8 and cp1252 prefixes as text."""

    def _is_binary_file(path: Path) -> bool:
        with path.open("rb") as handle:
            prefix = handle.read(module._BINARY_SNIFF_BYTES)
        return decode_text(prefix, partial=True) is None

    return _is_binary_file


class _HeldRead:
    """The read helper sniffs, sizes and decodes the same open file."""

    def __init__(self, path: Path, fd: int) -> None:
        self.fd = fd
        self.path = path

    def __str__(self) -> str:
        return str(self.path)

    def stat(self) -> os.stat_result:
        return os.fstat(self.fd)

    def open(self, mode: str, **kwargs: Any) -> Any:
        os.lseek(self.fd, 0, os.SEEK_SET)
        return os.fdopen(self.fd, mode, closefd=False, **kwargs)


def make_read_impl(module: ModuleType) -> Callable[..., Any]:
    """Return ``_read_impl`` that decodes UTF-8 (BOM stripped), cp1252 or cp850 text.

    A sniffed UTF-8 prefix with invalid bytes later is binary, unless it is plain
    ASCII and the file was read to its end.
    """

    def _read_impl(path: Path, offset: int, limit: Any, max_bytes: int | None = None) -> Any:
        if offset < 1:
            return {"error": "offset must be >= 1"}
        if limit is not None and (not isinstance(limit, int) or limit < 1):
            return {"error": "limit must be >= 1"}
        if max_bytes is not None and max_bytes < 1:
            return {"error": "max_bytes must be >= 1"}
        if not IS_WINDOWS:
            return read(path, offset, limit, max_bytes)
        try:
            fd = open_resolved(path, GENERIC_READ)
        except LinkComponentError as exc:
            return {"error": str(exc)}
        try:
            return read(_HeldRead(path, fd), offset, limit, max_bytes)
        finally:
            os.close(fd)

    def read(path: Path | _HeldRead, offset: int, limit: Any, max_bytes: int | None) -> Any:
        if module._is_binary_file(path):
            return module._read_binary_impl(path, max_bytes)

        truncated = False
        with path.open("rb") as handle:
            raw = handle.read() if max_bytes is None else handle.read(max_bytes + 1)
        if max_bytes is not None:
            truncated = len(raw) > max_bytes
            raw = raw[:max_bytes]
        decoded = decode_text(raw, partial=truncated, normalize_newlines=False)
        head = raw[: module._BINARY_SNIFF_BYTES]
        sniffed = decode_text(head, partial=True)
        # An ASCII start says nothing about the encoding, so a whole file decides for itself.
        undecided = head.isascii() and not truncated
        utf8_prefix = not undecided and sniffed is not None and sniffed.encoding == "utf-8"
        if decoded is None or (utf8_prefix and decoded.encoding != "utf-8"):
            # Text up front but binary further in: never return garbled text.
            return module._read_binary_impl(path, max_bytes)
        text = decoded.text
        if max_bytes is None:
            # Uncapped reads use universal newlines, as ``Path.read_text`` does.
            text = text.replace("\r\n", "\n").replace("\r", "\n")

        lines = text.splitlines(keepends=True)
        start = offset - 1
        effective_limit = len(lines) if limit is None else limit
        resolved_limit = min(len(lines), start + effective_limit)
        return {
            "path": str(path),
            "content": "".join(lines[start:resolved_limit]),
            "encoding": "utf-8",
            "offset": offset,
            "limit": effective_limit,
            "returned_lines": max(0, resolved_limit - start),
            "total_lines": None if truncated else len(lines),
            "truncated": truncated,
        }

    return _read_impl


def make_write_impl(module: ModuleType) -> Callable[..., Any]:
    """Return ``_write_impl`` that keeps an existing file's encoding, BOM and newline."""
    del module

    def _write_impl(path: Path, content: str) -> Any:
        if not IS_WINDOWS:
            path.parent.mkdir(parents=True, exist_ok=True)
        try:
            source = (
                os.fdopen(open_resolved(path, GENERIC_READ), "rb")
                if IS_WINDOWS
                else path.open("rb")
            )
        except LinkComponentError as exc:
            return {"error": str(exc)}
        except FileNotFoundError:
            style = None
            existed = False
        else:
            with source:
                style = decode_text(source.read())
            existed = True
        try:
            data = encode_text(content, style) if style is not None else encode_new_text(content)
        except ValueError as exc:
            return {"error": str(exc)}
        if IS_WINDOWS:
            try:
                fd = open_resolved(path, write=True)
            except LinkComponentError as exc:
                return {"error": str(exc)}
            with os.fdopen(fd, "wb") as target:
                target.truncate(0)
                target.write(data)
        else:
            path.write_bytes(data)
        return {"path": str(path), "bytes_written": len(data), "created": not existed}

    return _write_impl


def make_edit_impl(module: ModuleType) -> Callable[..., Any]:
    """Return ``_edit_impl`` that edits text without changing the file's encoding."""

    def _edit_impl(path: Path, old_text: Any, new_text: Any, edits: Any) -> Any:
        if not IS_WINDOWS:
            return edit(path, old_text, new_text, edits)
        try:
            fd = open_resolved(path, GENERIC_READ | GENERIC_WRITE)
        except LinkComponentError as exc:
            return {"error": str(exc)}
        with os.fdopen(fd, "r+b") as target:
            return edit(path, old_text, new_text, edits, target)

    def edit(
        path: Path, old_text: Any, new_text: Any, edits: Any, target: BinaryIO | None = None
    ) -> Any:
        decoded = decode_text(path.read_bytes() if target is None else target.read())
        if decoded is None:
            return {"error": f"Cannot edit '{path}': it is not a text file"}
        try:
            replacements = module._normalize_edits(
                old_text if isinstance(old_text, str) else None,
                new_text if isinstance(new_text, str) else None,
                edits,
            )
        except ValueError as exc:
            return {"error": str(exc)}

        updated = decoded.text
        for edit in replacements:
            before = edit["oldText"]
            count = updated.count(before)
            if count == 0:
                return {"error": f"Could not find oldText in '{path}': {before[:80]!r}"}
            if count > 1:
                return {
                    "error": (
                        f"oldText matched {count} locations in '{path}'; "
                        "provide a more specific edit."
                    )
                }
            updated = updated.replace(before, edit["newText"], 1)
        try:
            data = encode_text(updated, decoded)
        except ValueError as exc:
            return {"error": str(exc)}
        if target is None:
            path.write_bytes(data)
        else:
            target.seek(0)
            target.write(data)
            target.truncate()
        return {"path": str(path), "replacements": len(replacements), "bytes_written": len(data)}

    return _edit_impl


def wrap_spawn_kwargs(original: Callable[[], dict[str, Any]]) -> Callable[[], dict[str, Any]]:
    """Add ``CREATE_NO_WINDOW`` for children started by :func:`run_isolated` on Windows.

    Its children capture their output and need no console; sharing the caller's let a CLI
    such as ``pi`` retitle the host's terminal tab.
    """

    def spawn_kwargs() -> dict[str, Any]:
        kwargs = original()
        if _NO_WINDOW.get() and "creationflags" in kwargs:
            kwargs = {**kwargs, "creationflags": kwargs["creationflags"] | _CREATE_NO_WINDOW}
        return kwargs

    return spawn_kwargs


def wrap_no_window(original: Callable[..., Any]) -> Callable[..., Any]:
    """Run ``original`` so children it spawns through ``spawn_kwargs()`` get a hidden console.

    A runner spawned this way and its harness children no longer share the host's console, so
    none of them can retitle the host's terminal tab. The host stops runners through a
    console-independent shutdown event, and runners take no console input.
    """

    @functools.wraps(original)
    def no_window(*args: Any, **kwargs: Any) -> Any:
        with _hidden_console():
            return original(*args, **kwargs)

    return no_window


def wrap_no_window_async(
    original: Callable[..., Awaitable[Any]],
) -> Callable[..., Awaitable[Any]]:
    """Await ``original`` so children it spawns through ``spawn_kwargs()`` get a hidden console.

    The Codex app-server is one: Codex runs each hook through ``cmd.exe``, and without a
    console of its own that shell opens a visible window per tool call when the runner has
    none. The app-server stops through :func:`terminate_tree`, which never sends it CTRL_BREAK.
    """

    @functools.wraps(original)
    async def no_window(*args: Any, **kwargs: Any) -> Any:
        with _hidden_console():
            return await original(*args, **kwargs)

    return no_window


@contextlib.contextmanager
def _hidden_console() -> Iterator[None]:
    token = _NO_WINDOW.set(True)
    try:
        yield
    finally:
        _NO_WINDOW.reset(token)


def wrap_run_isolated(original: Callable[..., Any]) -> Callable[..., Any]:
    """Return ``run_isolated`` whose text-mode output is decoded as console output.

    A ``text=True`` call without an explicit encoding runs in bytes mode and decodes
    each stream with :func:`decode_console_output`, applying universal newlines. The
    child gets its own hidden console (see :func:`wrap_spawn_kwargs`), and a
    ``[cmd.exe, "/c", command]`` argv reaches cmd verbatim (see :func:`cmd_command_line`).
    """
    decoding = _wrap_decoding(original)

    def run_isolated(*args: Any, **kwargs: Any) -> Any:
        if args:
            args = (cmd_command_line(args[0]), *args[1:])
        token = _NO_WINDOW.set(True)
        try:
            return decoding(*args, **kwargs)
        finally:
            _NO_WINDOW.reset(token)

    return run_isolated


def cmd_command_line(argv: Any) -> Any:
    """Turn ``[cmd.exe, "/c", command]`` into a command line cmd reads verbatim on Windows.

    ``subprocess`` would quote the list with backslash escapes, which cmd does not undo, so
    ``echo "hi"`` printed ``\\"hi\\"``. ``/s /c "..."`` strips only the outer quotes.
    """
    if not IS_WINDOWS or isinstance(argv, str) or len(argv) != 3:
        return argv
    shell, flag, command = argv
    if Path(str(shell)).name.lower() not in ("cmd.exe", "cmd") or str(flag).lower() != "/c":
        return argv
    return f'"{shell}" /d /s /c "{command}"'


def _wrap_decoding(original: Callable[..., Any]) -> Callable[..., Any]:
    def run_isolated(*args: Any, **kwargs: Any) -> Any:
        if not kwargs.get("text") or any(
            kwargs.get(name) for name in ("encoding", "errors", "universal_newlines")
        ):
            return original(*args, **kwargs)
        kwargs["text"] = False
        try:
            completed = original(*args, **kwargs)
        except subprocess.TimeoutExpired as exc:
            exc.stdout = _decode_stream(exc.stdout)
            exc.stderr = _decode_stream(exc.stderr)
            raise
        completed.stdout = _decode_stream(completed.stdout)
        completed.stderr = _decode_stream(completed.stderr)
        return completed

    return run_isolated


def _decode_stream(data: Any) -> Any:
    if not isinstance(data, bytes):
        return data
    return decode_console_output(data).replace("\r\n", "\n").replace("\r", "\n")


__all__ = [
    "make_edit_impl",
    "make_is_binary_file",
    "make_read_impl",
    "make_write_impl",
    "wrap_run_isolated",
    "wrap_spawn_kwargs",
]
