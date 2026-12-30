"""A damaged picture is left out before Copilot sees it, and the person is told."""

from __future__ import annotations

import base64
import io
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest
from PIL import Image
from PIL.PngImagePlugin import PngInfo

from omnigent._fork import copilot_pictures, patches
from omnigent.harnesses.copilot_native import forwarder
from omnigent.inner import copilot_native_executor
from omnigent.inner.native_attachments import attachment_cache_dir
from omnigent.runtime import pending_inputs


def _png(damaged: bool = False) -> str:
    stored = io.BytesIO()
    Image.new("RGB", (8, 8), "red").save(stored, "PNG")
    data = bytearray(stored.getvalue())
    if damaged:  # one bit of the picture data, so that its checksum does not fit
        data[data.index(b"IDAT") + 6] ^= 1
    return "data:image/png;base64," + base64.b64encode(data).decode()


def _cut_off(kind: str, missing: int) -> str:
    """A picture without its last *missing* bytes."""
    stored = io.BytesIO()
    Image.radial_gradient("L").save(stored, kind)
    data = stored.getvalue()[:-missing]
    return f"data:image/{kind.lower()};base64," + base64.b64encode(data).decode()


def _with_a_long_note() -> str:
    """A sound PNG whose packed text note is more than Pillow takes."""
    note = PngInfo()
    note.add_text("comment", "x" * 2_000_000, zip=True)
    stored = io.BytesIO()
    Image.new("RGB", (8, 8), "red").save(stored, "PNG", pnginfo=note)
    return "data:image/png;base64," + base64.b64encode(stored.getvalue()).decode()


def _picture(name: str, uri: str) -> dict[str, Any]:
    return {"type": "input_image", "filename": name, "image_url": uri}


_LEFT_OUT = '[The picture "broken.png" is damaged, so it is left out]'
_NOT_LOADED = "[Attachment broken.png could not be loaded]"
_TOLD = (
    'The picture "broken.png" is damaged, so it is left out.'
    " Send your message again, or attach the picture in another format."
)


@pytest.mark.parametrize(
    ("block", "name"),
    [
        (_picture("broken.png", _png(damaged=True)), "broken.png"),
        (_picture("x.png", "data:image/png;base64,aGVsbG8="), "x.png"),
        (_picture('a]\n"b.png', _png(damaged=True)), "a___b.png"),
        (_picture("fine.png", _png()), None),
        (_picture("cut.gif", _cut_off("GIF", 2000)), "cut.gif"),
        # In doubt the model gets the picture, as with Claude Code and Codex.
        (_picture("cut.jpg", _cut_off("JPEG", 10)), None),
        # A limit of Pillow is no damage.
        (_picture("noted.png", _with_a_long_note()), None),
        # Nothing that Pillow reads, which says nothing about damage.
        (_picture("logo.svg", "data:image/svg+xml;base64,PHN2Zy8+"), None),
        ({"type": "input_text", "text": "hi"}, None),
    ],
)
def test_only_a_picture_that_cannot_be_decoded_is_damaged(
    block: dict[str, Any], name: str | None
) -> None:
    assert copilot_pictures.damaged_picture(block) == name


def test_the_terminal_gets_the_line_in_place_of_the_path(tmp_path: Path) -> None:
    blocks = [
        _picture("broken.png", _png(damaged=True)),
        _picture("fine.png", _png()),
        {"type": "input_text", "text": "look"},
    ]
    left_out, path, text = copilot_native_executor._content_to_text(blocks, tmp_path).split("\n\n")
    assert (left_out, text) == (_NOT_LOADED, "look")
    assert path.startswith("[Attached: ") and path.endswith("fine.png]")
    assert [file.name for file in attachment_cache_dir(tmp_path).iterdir()] == ["fine.png"]


async def test_the_terminals_message_is_matched_and_the_person_is_told(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    patches.install()
    typed: list[str] = []
    monkeypatch.setattr(
        copilot_native_executor,
        "inject_user_message",
        lambda _bridge_dir, *, content: typed.append(content),
    )
    executor = copilot_native_executor.CopilotNativeExecutor(tmp_path)
    monkeypatch.setattr(executor, "_ensure_ready", AsyncMock())
    content = [_picture("broken.png", _png(damaged=True)), {"type": "input_text", "text": "look"}]

    pending_inputs.reset_for_tests()
    sent = pending_inputs.record("conv_1", content)

    events = [e async for e in executor.run_turn([{"role": "user", "content": content}], [], "")]

    assert events[0].notice == _TOLD
    assert typed == [f"{_NOT_LOADED}\n\nlook"]
    # What the mirror makes of Copilot's record of it.
    record = {"type": "user.message", "id": "m1", "data": {"content": typed[0]}}
    bubble = forwarder._event_to_item(record, "copilot").item_data["content"][0]["text"]
    assert bubble == "look"
    assert pending_inputs.resolve_matching_text("conv_1", bubble).matched.pending_id == sent


async def test_an_acp_agent_gets_the_line_and_the_person_the_note() -> None:
    prompts: list[list[Any]] = []

    async def original(_self: Any, messages: list[Any], *_args: Any) -> Any:
        prompts.append(messages[-1]["content"])
        yield "reply"

    run_turn = copilot_pictures._leave_out_damaged(original, None)
    message = {"role": "user", "content": [_picture("broken.png", _png(damaged=True))]}
    events = [event async for event in run_turn(None, [message], [], "")]
    again = [event async for event in run_turn(None, [message], [], "")]

    assert [(events[0].notice, events[1]), (again[0].notice, again[1])] == [(_TOLD, "reply")] * 2
    # The server keeps one note of each: a later picture of the same name is told too.
    assert events[0].notice_about != again[0].notice_about
    assert prompts == [[{"type": "input_text", "text": _LEFT_OUT}]] * 2
    # The stored message keeps its picture.
    assert message["content"][0]["type"] == "input_image"
