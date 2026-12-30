"""Zip, Office, database and video files for the GitHub Copilot terminal.

Its executor already names every attachment by path. The server has to admit these files, the
launch has to allow their folder, and a fork, which starts an empty Copilot session, has to be
told which files came before.
"""

from __future__ import annotations

import logging
import os
from typing import TYPE_CHECKING, Any

from omnigent._fork.copilot_native_launch import HARNESS
from omnigent._fork.patches import Patch, register
from omnigent.runtime.launch_contributions import (
    LaunchContribution,
    LaunchContributor,
    LaunchRequest,
    LaunchStage,
    register_launch_contributor,
)

if TYPE_CHECKING:
    from pathlib import Path

    import httpx

_logger = logging.getLogger(__name__)

_ATTACHMENTS = "omnigent.inner.native_attachments"


def _with_copilot(original: frozenset[str], module: Any) -> frozenset[str]:  # noqa: ARG001
    return original | {HARNESS}


def _attachment_folder(bridge_dir: Path) -> Path:
    """Create the session's attachment folder, private as the files in it, and return it."""
    from omnigent.inner import native_attachments

    folder = native_attachments.attachment_cache_dir(bridge_dir)
    if os.name == "nt":
        from omnigent.inner import windows_attachments

        windows_attachments.ensure_directory(folder)
    else:
        folder.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        folder.mkdir(mode=0o700, exist_ok=True)
    return folder


def _contribution(request: LaunchRequest) -> LaunchContribution | None:
    """Allow the attachment folder, which is outside the workspace: Copilot would ask for it."""
    if request.harness != HARNESS or request.session_id is None:
        return None
    from omnigent.harnesses.copilot_native import bridge

    try:
        folder = _attachment_folder(bridge.bridge_dir_for_session_id(request.session_id))
    except (OSError, ValueError):
        _logger.warning(
            "copilot-native: GitHub Copilot will ask before it reads attached files",
            exc_info=True,
        )
        return None
    return LaunchContribution(args=("--add-dir", str(folder)))


async def with_earlier_files(
    client: httpx.AsyncClient,
    *,
    session_id: str,
    items: list[dict[str, Any]],
    bridge_dir: Path,
) -> list[dict[str, Any]]:
    """Return *items* with a last turn that names the files they attached, copied for this session.

    A long history reaches Copilot without its start, so the list stands at its end.
    """
    import asyncio

    from omnigent._fork import copilot_pictures
    from omnigent.inner import native_attachments

    lines: dict[str, None] = {}
    for item in items:
        content = item.get("content")
        if item.get("type") != "message" or not isinstance(content, list):
            continue
        for block in content:
            if not isinstance(block, dict) or block.get("type") not in (
                "input_image",
                "input_file",
            ):
                continue
            if native_attachments.has_unresolved_file_id(block):
                resolved = await native_attachments.resolve_file_id_block(
                    block, session_id=session_id, client=client
                )
                block = resolved[0] if resolved else block
            line = await asyncio.to_thread(copilot_pictures.reference_line, block, bridge_dir)
            lines[line] = None
    if not lines:
        return items
    text = "\n".join(["Files attached earlier in this conversation:", *lines])
    listing = {"type": "input_text", "text": text}
    return [*items, {"type": "message", "role": "user", "content": [listing]}]


register_launch_contributor(
    LaunchContributor(
        "copilot-native-attachments",
        61,
        frozenset({LaunchStage.NATIVE_SESSION}),
        _contribution,
    )
)
register(
    Patch(
        _ATTACHMENTS,
        "FILESYSTEM_ATTACHMENT_HARNESSES",
        _with_copilot,
        None,
        "a fork or switch to a Copilot terminal keeps the files of the history",
    )
)
register(
    Patch(
        _ATTACHMENTS,
        "FILESYSTEM_ATTACHMENT_UPLOAD_HARNESSES",
        _with_copilot,
        None,
        "a Copilot terminal takes zip, Office, database and video files",
    )
)
