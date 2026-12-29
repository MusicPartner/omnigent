"""The names the GitHub Copilot entries are shown by (fork feature).

Its own terminal is "GitHub Copilot", like Claude Code and Codex. The one without a terminal
has that name with a mark on its icon, and "GitHub Copilot (SDK)" where there is only text.
The ACP agent is "Copilot ACP". The web's names are in ``web/src/lib/forkHarnessNames.ts``.
"""

from __future__ import annotations

import dataclasses
import re
from typing import TYPE_CHECKING

from omnigent.acp_builtin_agents import COPILOT_CLI, builtin_started_by

if TYPE_CHECKING:
    from omnigent.onboarding.acp_auth import AcpAgentEntry

COPILOT_NAME = "GitHub Copilot"
COPILOT_SDK_NAME = f"{COPILOT_NAME} (SDK)"
COPILOT_ACP_NAME = "Copilot ACP"

# The built-in agent's name as earlier setups and people wrote it, e.g. "CoPilot-ACP".
_ACP_SPELLINGS = re.compile(r"\s*(github[\s_-]*)?copilot[\s_-]*(acp|cli)\s*", re.IGNORECASE)


def shown_acp_entry(entry: AcpAgentEntry) -> AcpAgentEntry:
    """Return *entry* under the built-in agent's name when it is that agent spelled another way.

    A name a person chose, such as "My Copilot", stays. The config is not rewritten.
    """
    started = builtin_started_by(entry.command)
    if (
        started is None
        or started[0] is not COPILOT_CLI
        or not COPILOT_CLI.is_started_by(started[1])
    ):
        return entry
    if not _ACP_SPELLINGS.fullmatch(entry.name):
        return entry
    return dataclasses.replace(entry, name=COPILOT_ACP_NAME)
