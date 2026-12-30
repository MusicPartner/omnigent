"""Fork capability declarations, kept out of the upstream ``test_harness_capabilities.py``."""

from __future__ import annotations

from omnigent.harness_capabilities import EffortFamily
from omnigent.harness_plugins import harness_capabilities
from omnigent.util.reasoning_effort import efforts_for_harness


def test_copilot_native_accepts_the_copilot_cli_effort_ladder() -> None:
    """copilot-native keeps a picked effort instead of dropping it as "no effort knob"."""
    caps = harness_capabilities()
    assert caps["copilot-native"].effort is EffortFamily.COPILOT_NATIVE
    assert efforts_for_harness("copilot-native") == frozenset(
        {"none", "minimal", "low", "medium", "high", "xhigh", "max"}
    )
    # SDK 2 takes them too; upstream's narrower ladder is the one of SDK 1.
    assert efforts_for_harness("copilot") == efforts_for_harness("copilot-native")
