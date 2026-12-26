"""A native terminal the web does not list gets no Terminal view and polls for ever."""

from __future__ import annotations

import re
from pathlib import Path

from omnigent.entities.session_resources import terminal_resource_id
from omnigent.harness_plugins import native_agents

_USE_TERMINALS = Path(__file__).resolve().parents[1] / "web/src/hooks/useTerminals.ts"


def test_the_web_lists_the_terminal_of_every_native_harness() -> None:
    listed = re.search(
        r"AGENT_TERMINAL_IDS[^\[]*\[([^\]]*)\]", _USE_TERMINALS.read_text(encoding="utf-8")
    )
    assert listed
    declared = {terminal_resource_id(agent.terminal_name, "main") for agent in native_agents()}

    assert declared - set(re.findall(r'"([^"]+)"', listed.group(1))) == set()
