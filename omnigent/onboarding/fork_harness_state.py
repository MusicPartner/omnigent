"""Which program a primary harness runs, whether it can start, and the sentence that says why not.

One rule for Claude Code, Codex and GitHub Copilot, with and without a terminal:

- the program is the one its start runs: the one its variable names, else the one on ``PATH``
  or in an install folder;
- its version is what it answers to ``--version``; the oldest allowed one is in its install spec;
- every screen shows the same sentence: the host's refusal, the report behind New Chat and
  Settings, and ``omni setup``.

Registered through ``omnigent/_fork/harness_state.py``.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from typing import NamedTuple

from omnigent.acp_builtin_agents import COPILOT_CLI
from omnigent.harness_availability import (
    HARNESS_BINARY_MISSING,
    HARNESS_CLI_UNRESPONSIVE,
    HARNESS_VERSION_TOO_LOW,
    HarnessAvailability,
)
from omnigent.harness_startup_config import resolve_harness_path
from omnigent.onboarding import harness_install
from omnigent.onboarding.fork_copilot_names import COPILOT_NAME, COPILOT_SDK_NAME
from omnigent.onboarding.provider_config import ANTHROPIC_FAMILY, OPENAI_FAMILY

COPILOT_CLI_KEY = f"acp:{COPILOT_CLI.slug}"


class _Program(NamedTuple):
    """A program's name for people, the harness whose variable names it, and its update."""

    name: str
    harness: str
    update: str

    @property
    def variable(self) -> str:
        return f"OMNIGENT_{self.harness.upper()}_PATH"


PROGRAMS = {
    ANTHROPIC_FAMILY: _Program("Claude Code", "claude", "claude update"),
    OPENAI_FAMILY: _Program("Codex", "codex", "npm install -g @openai/codex"),
    COPILOT_CLI_KEY: _Program(COPILOT_NAME, "copilot", "copilot update"),
}


def named_command(key: str) -> str | None:
    """Return the program that the variable for *key* names, or ``None`` for the usual one."""
    if key == OPENAI_FAMILY:
        # As its start does (``resolve_cli_binary`` with ``env_var``): a variable that names no
        # program is passed over, and only this one counts.
        named = os.environ.get(PROGRAMS[key].variable, "").strip()
        is_file = os.path.isfile(named) and os.access(named, os.X_OK)
        return named if is_file or (named and shutil.which(named)) else None
    return resolve_harness_path(PROGRAMS[key].harness) if key in PROGRAMS else None


def is_usual_program(key: str, program: str) -> bool:
    """Whether *program* is the one found for *key*, which the update command reaches."""
    # An ACP agent's command spells the same path with other slashes on Windows.
    usual = harness_install.harness_cli_binary(key) or ""
    paths = (os.path.normcase(os.path.normpath(path)) for path in (program, usual))
    return len(set(paths)) == 1


def update_step(key: str, program: str) -> str:
    """Return how to get a newer *program*, as a sentence without its full stop."""
    usual = is_usual_program(key, program)
    program = os.path.normpath(program)
    if not usual:
        return f"Update {program}"
    if named_command(key):
        variable = PROGRAMS[key].variable
        return (
            f"Update {program}, which {variable} names, or remove the variable and restart "
            "Omnigent"
        )
    return f"Run `{PROGRAMS[key].update}`"


def outdated_sentence(key: str, program: str, version: str | None) -> str:
    """Return what to say of *program*, whose *version* is too old or could not be read."""
    spec = harness_install.harness_install_spec(key)
    assert spec is not None
    found = f"{version} is too old" if version else "did not report its version"
    return (
        f"{PROGRAMS[key].name} {found}; {spec.min_version} or newer is needed. "
        f"{update_step(key, program)}."
    )


def _missing_sentence(key: str) -> str:
    name, variable = PROGRAMS[key].name, PROGRAMS[key].variable
    if named := named_command(key):
        return (
            f"{name} was not found: {variable} names {named}. Correct or remove the variable "
            "and restart Omnigent."
        )
    # ``omni setup`` installs the other two.
    install = harness_install.harness_install_display(key)
    step = install if key == COPILOT_CLI_KEY else _setup()
    return f"{name} is not installed. Run `{step}` on that machine to install it."


def _setup() -> str:
    from omnigent.cli_invocation import cli_invocation

    return f"{cli_invocation(name='omni')} setup"


def program_state(key: str, program: str | None) -> tuple[HarnessAvailability, str | None]:
    """Return whether *program*, found for the install key *key*, can start, and why not."""
    if program is None:
        return HARNESS_BINARY_MISSING, _missing_sentence(key)
    spec = harness_install.harness_install_spec(key)
    assert spec is not None
    timeout = harness_install.READINESS_CLI_PROBE_TIMEOUT_S
    try:
        if harness_install._harness_cli_version_satisfies(
            spec, program, timeout, raise_on_timeout=True
        ):
            return True, None
        version = harness_install._harness_cli_version_string(
            spec, program, timeout, raise_on_timeout=True
        )
    except subprocess.TimeoutExpired as slow:
        # A slow program is not an old one, so this does not ask for an update.
        return HARNESS_CLI_UNRESPONSIVE, (
            f"{PROGRAMS[key].name} did not report its version within {slow.timeout:.0f} seconds. "
            f"Run `{os.path.normpath(program)} --version` on that machine to see what holds it up."
        )
    return HARNESS_VERSION_TOO_LOW, outdated_sentence(key, program, version)


def key_state(key: str) -> tuple[HarnessAvailability, str | None]:
    """Return the state and sentence of an install key; ``(True, None)`` outside the rule."""
    from omnigent.onboarding.copilot_auth import copilot_sdk_installed

    if (
        key == harness_install.COPILOT_KEY
        and copilot_sdk_installed()
        and not harness_install.harness_cli_installed(key)
    ):
        # As after an update: each version of the SDK has a program of its own.
        return HARNESS_BINARY_MISSING, (
            f"{COPILOT_SDK_NAME} must download its program once. Press Install under "
            "Settings > Harnesses for that machine."
        )
    if key in PROGRAMS:
        return program_state(key, harness_install.harness_cli_binary(key))
    if key == harness_install.COPILOT_KEY and not harness_install.harness_cli_installed(key):
        # It runs the program that comes with it, so an installed one is never too old for it.
        return HARNESS_BINARY_MISSING, (
            f"{COPILOT_SDK_NAME} is not installed; it brings its own program. Run `{_setup()}` "
            "on that machine to install it."
        )
    return True, None


def harness_sentence(harness: str | None) -> str | None:
    """Return why this host cannot start *harness*, or ``None``.

    ``None`` also stands for a harness outside the common rule. The Claude SDK never gets a
    sentence: without a program of the host it runs the one that comes with it.
    """
    from omnigent.harness_entries import harness_entry
    from omnigent.onboarding.fork_acp_readiness import acp_start
    from omnigent.onboarding.harness_readiness import native_harness_terminal_supported

    # The older spellings of two terminals, which the common registry does not list.
    former = {"native-claude": "claude-native", "native-codex": "codex-native"}
    harness = former.get(harness or "", harness)
    entry = harness_entry(harness)
    if harness is None or entry is None:
        return None
    if entry.kind == "acp":
        return acp_start(harness).reason
    if entry == ("copilot", "headless"):
        return key_state(harness_install.COPILOT_KEY)[1]
    # Without tmux or psmux that comes first, and upstream's hint names it.
    no_terminal = entry.kind == "terminal" and not native_harness_terminal_supported(harness)
    if no_terminal or entry == ("claude", "headless"):
        return None
    return key_state(next(k for k, p in PROGRAMS.items() if p.harness == entry.program))[1]
