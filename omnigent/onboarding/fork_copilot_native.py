"""Readiness and install of native Copilot (``copilot-native``), the Copilot CLI's own TUI.

It runs the same CLI as the ``acp:copilot-cli`` agent, so both share one install key.
Registered through ``omnigent/_fork/copilot_native_install.py``.
"""

from __future__ import annotations

import click

from omnigent.harness_availability import HARNESS_BINARY_MISSING, HarnessAvailability

COPILOT_NATIVE_HARNESS = "copilot-native"
#: Every accepted spelling, as the readiness map lists them.
COPILOT_NATIVE_HARNESSES = frozenset(
    {COPILOT_NATIVE_HARNESS, "native-copilot", "github-copilot-native"}
)


def copilot_native_availability() -> HarnessAvailability:
    """Whether the launch finds a Copilot CLI: on ``PATH``, or named by the person.

    An ``acp:`` entry of the person does not count.
    """
    from omnigent.harnesses.copilot_native.main import resolve_copilot_executable

    try:
        resolve_copilot_executable()
    except click.ClickException:
        return HARNESS_BINARY_MISSING
    return True
