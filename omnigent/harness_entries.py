"""Which program a harness id starts and how it runs: one answer for every fork feature.

The web's side of this is ``harnessKind`` in ``web/src/lib/harnessRows.ts`` and
``harnessInventoryFamily`` in ``web/src/hooks/forkHarnessInventory.ts``.
"""

from __future__ import annotations

from typing import Literal, NamedTuple

from omnigent.acp_builtin_agents import builtin_acp_harness


class HarnessEntry(NamedTuple):
    """The program behind a harness id; it runs in a terminal, without one, or over ACP."""

    program: Literal["claude", "codex", "copilot"]
    kind: Literal["terminal", "headless", "acp"]


_ENTRIES = {
    "claude-native": HarnessEntry("claude", "terminal"),
    "claude-sdk": HarnessEntry("claude", "headless"),
    "codex-native": HarnessEntry("codex", "terminal"),
    "codex": HarnessEntry("codex", "headless"),
    "copilot-native": HarnessEntry("copilot", "terminal"),
    "copilot": HarnessEntry("copilot", "headless"),
    "acp:copilot-cli": HarnessEntry("copilot", "acp"),
}


def harness_entry(harness: str | None) -> HarnessEntry | None:
    """Return the entry of *harness*, or ``None`` for a program without fork behaviour.

    :param harness: A harness id, an alias or a variant, e.g. ``"github-copilot"`` or
        ``"acp:copilot-cli--review"``.
    """
    # Lazy: the registry of harnesses loads the features that add to it.
    from omnigent.harness_aliases import canonicalize_harness

    return _ENTRIES.get(builtin_acp_harness(harness) or canonicalize_harness(harness) or "")
