"""The names the GitHub Copilot entries are shown by (fork feature).

The terminal and the version without one are both "GitHub Copilot"; the ACP agent is
"Copilot ACP". The web's side of this is ``web/src/lib/forkHarnessNames.ts``.
"""

from __future__ import annotations

import dataclasses
import re
from typing import TYPE_CHECKING

from omnigent.acp_builtin_agents import COPILOT_CLI, builtin_started_by

if TYPE_CHECKING:
    from omnigent.onboarding.acp_auth import AcpAgentEntry

COPILOT_NAME = "GitHub Copilot"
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


def as_in_config(saved: list[AcpAgentEntry], named: list[AcpAgentEntry]) -> list[AcpAgentEntry]:
    """Return *saved* with the config's own spelling where an entry was shown under another name.

    :param saved: The entries about to be written, as they were shown.
    :param named: The entries as the config names them.
    """
    in_config = {(entry.name, entry.command) for entry in named}
    spelled = {
        (shown.name, shown.command): entry.name
        for entry in named
        if (shown := shown_acp_entry(entry)).name != entry.name
        and (shown.name, shown.command) not in in_config
    }
    return [
        dataclasses.replace(entry, name=spelled.get((entry.name, entry.command), entry.name))
        for entry in saved
    ]
