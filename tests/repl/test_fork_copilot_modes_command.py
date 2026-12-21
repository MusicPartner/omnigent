"""``/modes`` shows what a Copilot session reported, and says so when it reported nothing."""

from types import SimpleNamespace

import pytest
from omnigent_ui_sdk import RichBlockFormatter

from omnigent._fork.copilot_capabilities import LABEL
from omnigent.repl._repl import handle_slash_command
from tests.repl.helpers import CapturingHost

RECORD = (
    '{"backend":"sdk","permission":["manual","assisted"],"execution":["agent","plan"],'
    '"subagents":true,"fleet":false,"applied":["assisted","plan"]}'
)


class _Sessions:
    def __init__(self, labels: dict[str, str]) -> None:
        self.labels = labels

    async def get(self, session_id: str, **_: object) -> SimpleNamespace:
        return SimpleNamespace(labels=self.labels)


@pytest.mark.parametrize(
    "session_id,labels,expected",
    [
        ("conv_a", {LABEL: RECORD}, ["permission mode: assisted (offers manual, assisted)"]),
        ("conv_a", {LABEL: RECORD}, ["execution mode: plan (offers agent, plan)"]),
        ("conv_a", {}, ["has not reported any"]),
        (None, {}, ["has not reported any"]),
    ],
)
async def test_modes_command(session_id: str | None, labels: dict, expected: list[str]) -> None:
    host = CapturingHost()
    client = SimpleNamespace(sessions=_Sessions(labels))
    session = SimpleNamespace(session_id=session_id)
    await handle_slash_command("/modes", session, client, host, RichBlockFormatter())  # type: ignore[arg-type]
    assert all(line in host.text for line in expected)
