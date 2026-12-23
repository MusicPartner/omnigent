"""Serve cp1252, cp850 and BOM-prefixed files to the file viewer and diffs as UTF-8 text."""

from __future__ import annotations

from collections.abc import AsyncGenerator, Callable
from pathlib import Path
from types import ModuleType
from typing import Any

from omnigent.windows_text import UTF8_BOM, decode_text

_REPLACEMENT_CHARACTER = chr(0xFFFD)
_BYTE_ORDER_MARK = chr(0xFEFF)


def wrap_cap_file_bytes(original: Callable[..., Any]) -> Callable[..., Any]:
    """Return ``_cap_file_bytes`` that presents cp1252 text as UTF-8 and drops a BOM."""

    def _cap_file_bytes(rel: str, raw: bytes) -> Any:
        capped = original(rel, raw)
        if capped.is_text:
            # NUL is valid UTF-8, but no text file has it (e.g. UTF-16 without a BOM).
            if b"\x00" in capped.data:
                return _with_data(capped, capped.data, is_text=False)
            if not capped.data.startswith(UTF8_BOM):
                return capped
            return _with_data(capped, capped.data[len(UTF8_BOM) :], is_text=True)
        decoded = decode_text(capped.data, partial=capped.truncated, normalize_newlines=False)
        if decoded is None:
            return capped
        return _with_data(capped, decoded.text.encode("utf-8"), is_text=True)

    return _cap_file_bytes


def _with_data(file_bytes: Any, data: bytes, *, is_text: bool) -> Any:
    from dataclasses import replace

    return replace(file_bytes, data=data, is_text=is_text)


def wrap_read_base_file(
    original: Callable[..., AsyncGenerator[Any]], module: ModuleType
) -> Callable[..., AsyncGenerator[Any]]:
    """Return ``read_base_file`` that re-sends cp1252 or BOM-prefixed blobs as UTF-8."""
    response_type = module.ReadBaseFileResponse
    metadata_type = module.FileMetadata

    async def read_base_file(*args: Any, **kwargs: Any) -> AsyncGenerator[Any]:
        messages = [message async for message in original(*args, **kwargs)]
        first = messages[0] if messages else None
        if first is None or not first.HasField("metadata") or first.metadata.truncated:
            for message in messages:
                yield message
            return
        content = b"".join(message.data for message in messages[1:])
        decoded = None
        if first.metadata.encoding == module.CONTENT_ENCODING_BINARY or content.startswith(
            UTF8_BOM
        ):
            decoded = decode_text(content, normalize_newlines=False)
        if decoded is None:
            for message in messages:
                yield message
            return
        data = decoded.text.encode("utf-8")
        yield response_type(
            metadata=metadata_type(
                size=len(data),
                truncated=False,
                encoding=module.CONTENT_ENCODING_UTF8,
                content_type=first.metadata.content_type,
            )
        )
        for start in range(0, len(data), module._READ_CHUNK_BYTES):
            yield response_type(data=data[start : start + module._READ_CHUNK_BYTES])

    return read_base_file


def wrap_diff(original: Callable[..., Any], module: ModuleType) -> Callable[..., Any]:
    """Return ``WorkspaceReader.diff`` whose ``after`` text is decoded without U+FFFD."""

    def diff(self: Any, session_id: str, relative_path: str) -> Any:
        payload = original(self, session_id, relative_path)
        after = payload.get("after")
        if not isinstance(after, str):
            return payload
        if _REPLACEMENT_CHARACTER in after:
            try:
                with self._resolve(relative_path).open("rb") as handle:
                    raw = handle.read(module._MAX_READ_BYTES)
            except OSError:
                return payload
            decoded = decode_text(raw, normalize_newlines=False)
            if decoded is not None:
                payload["after"] = decoded.text
        elif after.startswith(_BYTE_ORDER_MARK):
            payload["after"] = after[1:]
        return payload

    return diff


def wrap_get_baseline(original: Callable[..., Any], module: ModuleType) -> Callable[..., Any]:
    """Return ``GitFilesystemRegistry.get_baseline`` that decodes cp1252 blobs correctly."""

    def get_baseline(self: Any, path: str) -> Any:
        baseline = original(self, path)
        if baseline is None or _REPLACEMENT_CHARACTER not in baseline:
            return baseline
        normalized = module._normalize_path(path, self._cwd)
        if normalized is None:
            return baseline
        try:
            git_path = (Path(self._cwd).relative_to(self._git_root) / normalized).as_posix()
            result = self._run_git(["git", "show", f"HEAD:{git_path}"])
        except (ValueError, OSError):
            return baseline
        if result.returncode != 0:
            return baseline
        decoded = decode_text(result.stdout, normalize_newlines=False)
        return decoded.text if decoded is not None else baseline

    return get_baseline
