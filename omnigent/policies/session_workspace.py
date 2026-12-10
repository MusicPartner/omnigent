"""The workspace root a session's absolute write paths are judged against.

``worktree_guard`` was written for relative worker paths, but native harnesses such as
Claude Code always send an absolute ``file_path``. The server records each session's
workspace when it builds the policy engine; the guard then treats an absolute path
inside that root like the equivalent relative path. A session with no record keeps the
upstream behaviour: every absolute path is denied.

The root is a path on the session's host, which may be another machine and another
operating system than the policy server. Links and 8.3 short names are resolved only
when the root is a directory on this machine; otherwise the comparison is lexical.
"""

from __future__ import annotations

import ntpath
import os
import posixpath
import re
from collections.abc import Mapping
from typing import Any

_MAX_SESSIONS = 4096
_WINDOWS_ROOT = re.compile(r"^[A-Za-z]:[\\/]|^\\\\")
_roots: dict[str, str] = {}


def record(conversation_id: str, workspace: str | None) -> None:
    """Remember *conversation_id*'s workspace root; ``None`` forgets it."""
    _roots.pop(conversation_id, None)
    if not workspace:
        return
    while len(_roots) >= _MAX_SESSIONS:
        _roots.pop(next(iter(_roots)))
    _roots[conversation_id] = workspace


def workspace_root(event: Mapping[str, Any]) -> str | None:  # type: ignore[explicit-any]
    """
    The workspace root recorded for the session *event* belongs to.

    :param event: Policy event whose ``context.conversation_id`` names the session.
    :returns: The root, e.g. ``"C:\\work\\repo"``; ``None`` when unrecorded.
    """
    context = event.get("context")
    conversation_id = context.get("conversation_id") if isinstance(context, Mapping) else None
    return _roots.get(conversation_id) if isinstance(conversation_id, str) else None


def _windows_parts(path: str) -> tuple[str, list[str]] | None:
    """Split an absolute Windows path into its drive and ``..``-free components."""
    path = path.replace("/", "\\")
    if path.upper().startswith("\\\\?\\UNC\\"):
        path = "\\\\" + path[8:]
    elif path.startswith("\\\\?\\"):
        path = path[4:]
    drive, tail = ntpath.splitdrive(path)
    if not drive or not tail.startswith("\\"):
        return None
    parts: list[str] = []
    for part in tail.split("\\"):
        if part in ("", "."):
            continue
        if part == "..":
            if not parts:
                return None
            parts.pop()
        elif part != part.rstrip(". "):
            # Windows drops trailing dots and spaces, so ".. " is a parent segment.
            return None
        else:
            parts.append(part)
    return drive, parts


def _posix_parts(path: str) -> list[str] | None:
    """Split an absolute POSIX path into its ``..``-free components."""
    if not path.startswith("/"):
        return None
    return [part for part in posixpath.normpath(path).split("/") if part]


def _ascii_fold(part: str) -> str:
    """Lower-case ASCII letters only: NTFS keeps non-ASCII look-alikes (the Kelvin sign) apart."""
    return "".join(ch.lower() if ch.isascii() else ch for ch in part)


def _relative(root: str, path: str, *, windows: bool) -> str | None:
    """Lexically express *path* relative to *root* with ``/``; ``None`` when outside."""
    if windows:
        root_split, path_split = _windows_parts(root), _windows_parts(path)
        if root_split is None or path_split is None:
            return None
        if _ascii_fold(root_split[0]) != _ascii_fold(path_split[0]):
            return None
        root_parts, path_parts = root_split[1], path_split[1]
        folded = [_ascii_fold(part) for part in path_parts[: len(root_parts)]]
        inside = folded == [_ascii_fold(part) for part in root_parts]
    else:
        posix_root, posix_path = _posix_parts(root), _posix_parts(path)
        if posix_root is None or posix_path is None:
            return None
        root_parts, path_parts = posix_root, posix_path
        inside = path_parts[: len(root_parts)] == root_parts
    if not inside:
        return None
    return "/".join(path_parts[len(root_parts) :]) or "."


def relative_path_inside(root: str, path: str) -> str | None:
    """
    Express an absolute *path* inside *root* as a relative path.

    :param root: The session's workspace root, e.g. ``"C:\\work\\repo"`` or ``"/work/repo"``.
    :param path: A tool's path argument, e.g. ``"c:/work/repo/src\\a.py"``.
    :returns: The ``/``-separated path below *root* (``"src/a.py"``, ``"."`` for the root
        itself); ``None`` when *path* is relative, outside *root* or cannot be resolved.
    """
    windows = _WINDOWS_ROOT.match(root) is not None
    absolute = (_windows_parts(path) if windows else _posix_parts(path)) is not None
    if not absolute or "\x00" in path:
        return None
    if windows != (os.name == "nt") or not os.path.isdir(root):
        return _relative(root, path, windows=windows)
    try:
        # realpath follows symlinks and junctions and expands 8.3 short names.
        return _relative(os.path.realpath(root), os.path.realpath(path), windows=windows)
    except (OSError, ValueError):
        return None
