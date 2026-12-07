"""Fork-owned tests for ``omnigent session create``, kept out of the upstream test file."""

from __future__ import annotations

import click
import httpx
import pytest

from omnigent._fork.host_workspace_path import is_host_absolute_path
from omnigent.session_create_cli import queue_message


def _client(status: int, body: dict) -> httpx.Client:
    return httpx.Client(
        base_url="http://server.example",
        transport=httpx.MockTransport(lambda request: httpx.Response(status, json=body)),
    )


def test_a_denied_message_names_the_servers_reason() -> None:
    client = _client(202, {"queued": False, "denied": True, "reason": "No secrets in prompts"})
    with pytest.raises(click.ClickException) as raised:
        queue_message(client, "conv_a", "hi")
    assert "a policy denied its message: No secrets in prompts" in raised.value.message


def test_a_denied_message_without_a_reason_still_reads_as_a_sentence() -> None:
    client = _client(202, {"queued": False, "denied": True})
    with pytest.raises(click.ClickException) as raised:
        queue_message(client, "conv_a", "hi")
    assert raised.value.message.endswith("a policy denied its message.")


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("/srv/app", True),
        (r"D:\work", True),
        ("D:/work", True),
        (r"\\server\share\app", True),
        ("repo", False),
        (r"work\app", False),
        ("D:work", False),
        ("~/app", False),
    ],
)
def test_host_workspace_accepts_posix_drive_and_unc_paths(path: str, expected: bool) -> None:
    assert is_host_absolute_path(path) is expected
