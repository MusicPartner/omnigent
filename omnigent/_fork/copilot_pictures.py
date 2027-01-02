"""A damaged picture is left out before Copilot sees it.

Copilot keeps a picture in its session and sends it again with every call, so one that the model
cannot decode stops the chat for good. A line naming it takes its place, and the person is told.
The terminal gets a picture as a path, and an ACP agent as data in the prompt.
"""

from __future__ import annotations

import functools
import io
import re
import uuid
from collections.abc import AsyncIterator, Callable, Mapping
from pathlib import Path
from typing import Any

from omnigent._fork.patches import Patch, register

# What a model takes as a picture. Pillow does not read others, such as SVG.
_CHECKED = frozenset({"image/png", "image/jpeg", "image/gif", "image/webp"})
_LINE = '[The picture "{name}" is damaged, so it is left out]'


def damaged_picture(block: Mapping[str, object]) -> str | None:
    """Return the name of *block*'s picture when it cannot be decoded, else ``None``."""
    from PIL import Image

    from omnigent.inner.native_attachments import decode_data_uri

    data_uri = block.get("image_url") or block.get("file_data")
    decoded = decode_data_uri(data_uri) if isinstance(data_uri, str) else None
    if decoded is None or decoded[1] not in _CHECKED:
        return None
    try:
        with Image.open(io.BytesIO(decoded[0])) as picture:
            picture.verify()  # the checksums of a PNG
        with Image.open(io.BytesIO(decoded[0])) as picture:
            picture.load()  # the picture data of the other kinds
    except (SyntaxError, OSError) as error:  # what Pillow says of a damaged file
        # A JPEG without its last bytes still shows, so in doubt the model gets it.
        if decoded[1] == "image/jpeg" and "truncated" in str(error):
            return None
        return re.sub(r'[\[\]"\r\n]', "_", str(block.get("filename") or "picture"))
    except Exception:  # noqa: BLE001 - a limit of Pillow, such as for a long text note
        return None
    return None


def reference_line(block: Mapping[str, object], bridge_dir: Path) -> str:
    """The line that a terminal gets for *block*: its path, or that it could not be loaded.

    The mirror, the server and the page take out both, so the bubble matches the sent message.
    """
    from omnigent.inner.native_attachments import (
        attachment_reference_line,
        unresolved_attachment_marker,
    )

    if damaged_picture(block) is not None:
        return unresolved_attachment_marker(block)
    return attachment_reference_line(block, bridge_dir)


def damaged_notice(names: list[str]) -> str:
    """What the chat tells the person about the pictures *names* that are left out."""
    quoted = ", ".join(f'"{name}"' for name in names)
    subject = (
        f"The picture {quoted} is damaged, so it is"
        if len(names) == 1
        else f"The {len(names)} pictures {quoted} are damaged, so they are"
    )
    return f"{subject} left out. Send your message again, or attach the picture in another format."


def _without_damaged(messages: list[Any]) -> tuple[list[Any], list[str]]:
    """*messages* whose last one of the person names its damaged pictures, and those names."""
    for at in range(len(messages) - 1, -1, -1):
        message = messages[at]
        if not isinstance(message, dict) or message.get("role") != "user":
            continue
        content, names = message.get("content"), []
        if isinstance(content, list):
            content = list(content)
            for index, block in enumerate(content):
                if isinstance(block, dict) and (name := damaged_picture(block)) is not None:
                    names.append(name)
                    content[index] = {"type": "input_text", "text": _LINE.format(name=name)}
        if names:
            messages = [*messages]
            messages[at] = {**message, "content": content}
        return messages, names
    return messages, []


def _leave_out_damaged(
    original: Callable[..., Any], _module: Any, *, replace: bool = True
) -> Callable[..., Any]:
    """Tell the person of the damaged pictures of a turn.

    :param replace: Put the line in the place of the picture. A terminal's executor does not
        need it, as it writes its own with :func:`reference_line`.
    """

    @functools.wraps(original)
    async def run_turn(
        self: Any, messages: list[Any], *args: Any, **kwargs: Any
    ) -> AsyncIterator[Any]:
        from omnigent._fork.copilot_session_report import SessionReport

        without, names = _without_damaged(messages)
        if names:
            yield SessionReport(notice=damaged_notice(names), notice_about=uuid.uuid4().hex)
        async for event in original(self, without if replace else messages, *args, **kwargs):
            yield event

    return run_turn


for _module, _attr, _factory, _fingerprint in (
    (
        "omnigent.inner.acp_executor",
        "AcpExecutor.run_turn",
        _leave_out_damaged,
        "fe78cd5a7807d006",
    ),
    (
        "omnigent.inner.copilot_native_executor",
        "CopilotNativeExecutor.run_turn",
        functools.partial(_leave_out_damaged, replace=False),
        "b2581bba92bc0711",
    ),
):
    register(
        Patch(
            _module,
            _attr,
            _factory,
            _fingerprint,
            "send no picture that cannot be decoded, which the agent would keep sending",
            layer=3,
        )
    )
