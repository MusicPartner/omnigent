"""What an ACP agent gets of attached files and of a conversation that is replayed."""

from __future__ import annotations

import base64

import pytest

from omnigent._fork import patches
from omnigent.inner.acp_executor import AcpExecutor

patches.install()


@pytest.mark.parametrize(
    ("media_type", "content"),
    [
        ("application/json", '{"a": "Å"}'),
        ("application/json;charset=utf-8", "[]"),
        ("application/xml", "<a/>"),
        ("application/yaml", "a: 1"),
        ("application/x-yaml", "a: 1"),
        ("text/csv", "a,b"),
    ],
)
def test_a_text_attachment_reaches_the_agent_whatever_its_media_type(
    media_type: str, content: str
) -> None:
    payload = base64.b64encode(content.encode()).decode()
    block = {
        "type": "input_file",
        "filename": "data",
        "file_data": f"data:{media_type};base64,{payload}",
    }
    expected = f"--- attached file: data ---\n{content}\n--- end of data ---"
    assert AcpExecutor._text_from_blocks([block]) == expected


@pytest.mark.parametrize("media_type", ["application/pdf", "application/jsonp", "image/png"])
def test_another_attachment_is_only_named(media_type: str) -> None:
    block = {"type": "input_file", "filename": "a", "file_data": f"data:{media_type};base64,AAA="}
    assert AcpExecutor._text_from_blocks([block]) == "[attached file: a]"
