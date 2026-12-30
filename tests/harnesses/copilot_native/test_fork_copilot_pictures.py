"""A damaged picture is left out before Copilot sees it, and the person is told."""

from __future__ import annotations

import base64
import io
import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from PIL import Image

from omnigent._fork import copilot_pictures, patches
from omnigent.harnesses.copilot_native import forwarder
from omnigent.inner import copilot_native_executor
from omnigent.inner.native_attachments import attachment_cache_dir


def _png(damaged: bool = False) -> str:
    stored = io.BytesIO()
    Image.new("RGB", (8, 8), "red").save(stored, "PNG")
    data = bytearray(stored.getvalue())
    if damaged:  # one bit of the picture data, so that its checksum does not fit
        data[data.index(b"IDAT") + 6] ^= 1
    return "data:image/png;base64," + base64.b64encode(data).decode()


def _cut_off(kind: str) -> str:
    """A picture whose second half is missing."""
    stored = io.BytesIO()
    Image.radial_gradient("L").save(stored, kind)
    half = stored.getvalue()[: len(stored.getvalue()) // 2]
    return f"data:image/{kind.lower()};base64," + base64.b64encode(half).decode()


def _picture(name: str, uri: str) -> dict[str, Any]:
    return {"type": "input_image", "filename": name, "image_url": uri}


_LEFT_OUT = '[The picture "broken.png" is damaged, so it is left out]'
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
        (_picture("cut.jpg", _cut_off("JPEG")), "cut.jpg"),
        (_picture("cut.gif", _cut_off("GIF")), "cut.gif"),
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
    assert (left_out, text) == (_LEFT_OUT, "look")
    assert path.startswith("[Attached: ") and path.endswith("fine.png]")
    assert [file.name for file in attachment_cache_dir(tmp_path).iterdir()] == ["fine.png"]


@pytest.mark.parametrize(
    ("typed", "shown"),
    [
        (f"{_LEFT_OUT}\n\nlook", "look"),
        # Without text the line stays, so that the message still shows as sent.
        (_LEFT_OUT, _LEFT_OUT),
    ],
)
async def test_the_mirror_takes_the_line_out_of_the_bubble_and_tells_the_person(
    typed: str, shown: str, tmp_path: Path
) -> None:
    events = tmp_path / "events.jsonl"
    events.write_text(
        json.dumps({"type": "user.message", "id": "m1", "data": {"content": typed}}) + "\n",
        encoding="utf-8",
    )
    patches.install()
    actions, _, _ = forwarder._read_new_forward_events(events, 0, [], "copilot", "")
    posted: list[dict[str, Any]] = []

    def answer(request: httpx.Request) -> httpx.Response:
        posted.append(json.loads(request.content)["data"])
        return httpx.Response(202)

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(answer), base_url="http://server"
    ) as client:
        await forwarder._deliver_forward_actions(
            client,
            session_id="conv_1",
            bridge_dir=tmp_path,
            state=forwarder._ForwardState(),
            actions=actions,
        )

    # The note comes after the message that it is about.
    message, note = posted
    assert message["item_data"]["content"][0]["text"] == shown
    assert (note["item_data"]["message"], note["item_data"]["level"]) == (_TOLD, "info")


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
