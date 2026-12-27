"""Claude's session files of a session that runs in its own Claude folder.

A routed Claude session has a private ``CLAUDE_CONFIG_DIR`` in its bridge directory
(:mod:`omnigent.project_config_isolation`). Upstream looks for Claude's process records and
for a fork's source transcript in the runner's own Claude folder only.
"""

from __future__ import annotations

import functools
from collections.abc import Callable, Iterator
from contextvars import ContextVar
from pathlib import Path
from typing import TYPE_CHECKING, Any

from omnigent._fork.patches import Patch, register

if TYPE_CHECKING:
    from types import ModuleType

_CLAUDE_MAIN = "omnigent.harnesses.claude_native.main"
_STATUS_FILE = "omnigent.harnesses.claude_native.status_file"

# Set while a fork clones its source: no other transcript lookup reads the private folders.
_cloning: ContextVar[bool] = ContextVar("claude_clone_reads_private_folders", default=False)


def _private_config_dirs() -> list[Path]:
    """The private Claude folders of the sessions this user's runners started."""
    from omnigent.harnesses.claude_native import bridge
    from omnigent.project_config_isolation import CLAUDE_CONFIG_DIR_NAME

    return list(bridge._BRIDGE_ROOT.glob(f"*/{CLAUDE_CONFIG_DIR_NAME}"))


def _wrap_live_records(
    original: Callable[..., Iterator[Any]], _module: ModuleType
) -> Callable[..., Iterator[Any]]:
    @functools.wraps(original)
    def records(session_id: str, config_dir: Path | None) -> Iterator[Any]:
        yield from original(session_id, config_dir)
        if config_dir is None:
            for private in _private_config_dirs():
                yield from original(session_id, private)

    return records


def _wrap_clone(
    original: Callable[..., Path | None], _module: ModuleType
) -> Callable[..., Path | None]:
    @functools.wraps(original)
    def clone(**kwargs: Any) -> Path | None:
        token = _cloning.set(True)
        try:
            return original(**kwargs)
        finally:
            _cloning.reset(token)

    return clone


def _wrap_find(
    original: Callable[..., Path | None], module: ModuleType
) -> Callable[..., Path | None]:
    @functools.wraps(original)
    def find(external_session_id: str, *, exclude: Path | None = None) -> Path | None:
        found = original(external_session_id, exclude=exclude)
        if not _cloning.get() or not module._CLAUDE_SESSION_ID_RE.fullmatch(external_session_id):
            return found
        # A resume leaves a copy in the runner's folder that stops at that resume, so the
        # file written last is the one that holds the whole conversation.
        candidates = [] if found is None else [found]
        for private in _private_config_dirs():
            candidates.extend(private.glob(f"projects/*/{external_session_id}.jsonl"))
        return max(candidates, key=lambda path: path.stat().st_mtime, default=None)

    return find


register(
    Patch(
        _STATUS_FILE,
        "_live_session_records",
        _wrap_live_records,
        "8892a2656f8569aa",
        "find the Claude processes of a session with its own Claude folder",
    )
)
register(
    Patch(
        _CLAUDE_MAIN,
        "_clone_claude_transcript",
        _wrap_clone,
        "30bfea13ae26742c",
        "let a fork's clone read its source's private Claude folder",
    )
)
register(
    Patch(
        _CLAUDE_MAIN,
        "_find_claude_transcript",
        _wrap_find,
        "1ef056f69379ad48",
        "clone the newest transcript of a session with its own Claude folder",
    )
)
