"""Readiness and install of native Copilot (``copilot-native``), the Copilot CLI's own TUI.

It runs the same CLI as the ``acp:copilot-cli`` agent, so both share one install key.
Registered through ``omnigent/_fork/copilot_native_install.py``.
"""

from __future__ import annotations

from omnigent.harness_availability import HARNESS_BINARY_MISSING, HarnessAvailability
from omnigent.onboarding import fork_copilot_install

COPILOT_NATIVE_HARNESS = "copilot-native"
#: Every accepted spelling, as the readiness map lists them.
COPILOT_NATIVE_HARNESSES = frozenset(
    {COPILOT_NATIVE_HARNESS, "native-copilot", "github-copilot-native"}
)


def copilot_native_availability() -> HarnessAvailability:
    """Whether the Copilot CLI is installed; an ``acp:`` entry of the person does not count."""
    return fork_copilot_install.copilot_cli_path() is not None or HARNESS_BINARY_MISSING
