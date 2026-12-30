"""Which program a primary harness runs, whether it can start, and the sentence that says why not.

One rule for Claude Code, Codex and GitHub Copilot, with and without a terminal. A Claude SDK
without a program of the host, and a Copilot SDK without ``COPILOT_CLI_PATH``, run their own:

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
from collections.abc import Mapping
from typing import NamedTuple

from omnigent._platform import resolve_cli_binary
from omnigent.acp_builtin_agents import COPILOT_CLI, builtin_fetched_by
from omnigent.harness_availability import (
    HARNESS_BINARY_MISSING,
    HARNESS_CLI_UNRESPONSIVE,
    HARNESS_VERSION_TOO_LOW,
    HarnessAvailability,
)
from omnigent.harness_startup_config import config_harness_path_override, resolve_harness_path
from omnigent.onboarding import harness_install
from omnigent.onboarding.fork_copilot_names import COPILOT_NAME, COPILOT_SDK_NAME
from omnigent.onboarding.provider_config import ANTHROPIC_FAMILY, OPENAI_FAMILY

COPILOT_CLI_KEY = f"acp:{COPILOT_CLI.slug}"
# The states in which a start is refused: the program is too old, or nobody can tell.
VERSION_STATES = (HARNESS_VERSION_TOO_LOW, HARNESS_CLI_UNRESPONSIVE)
_State = tuple[HarnessAvailability, str | None]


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


def fetched_sentence(command: str) -> str | None:
    """Return why an agent's *command* that fetches GitHub Copilot is not started, or ``None``."""
    agent = builtin_fetched_by(command)
    if agent is None:
        return None
    return (
        f"The agent's command fetches {COPILOT_NAME} as the package {agent.package}, so Omnigent "
        f"cannot check its version before the start. Install {COPILOT_NAME} on that machine and "
        f"use `{agent.program} {' '.join(agent.args)}` as the command."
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


# What each program file said last, by path, time of change and size. A start counts it when the
# program is too slow to answer again.
_last_versions: dict[tuple[str, int, int], str] = {}


def remember_version(file: tuple[str, int, int] | None, version: str | None) -> None:
    """Keep the *version* that the program *file* reported."""
    if file and version:
        # One program can be spelled with other letter case or slashes on Windows.
        _last_versions[os.path.normcase(file[0]), file[1], file[2]] = version


def last_version(binary: str) -> str | None:
    """Return what *binary* reported before, if the file is still the same."""
    file = harness_install._binary_signature(binary)
    if file is None:
        return None
    return _last_versions.get((os.path.normcase(file[0]), file[1], file[2]))


def reported_version(program: str, env: Mapping[str, str], timeout: float) -> str | None:
    """Ask *program* for its version as a start with *env* runs it, ``None`` when unreadable.

    No kept answer while the program answers: a newer version downloads beside an unchanged
    program. That can only raise the version between this check and the start.

    :raises subprocess.TimeoutExpired: When there is no answer within *timeout* seconds.
    """
    from omnigent.inner._proc import run_isolated

    file = harness_install._binary_signature(program)
    try:
        answer = run_isolated(
            [program, "--version"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout,
            cwd=harness_install._cli_probe_cwd(),
            env=dict(env),
        )
    except OSError:
        return None
    if answer.returncode != 0:
        return None
    output = f"{answer.stdout or ''}\n{answer.stderr or ''}"
    version = harness_install._parse_harness_cli_version(output)
    remember_version(file, version)
    return version


def slow_sentence(key: str, program: str, timeout: float) -> str:
    """Return what to say of *program* that gave no version within *timeout* seconds."""
    spec = harness_install.harness_install_spec(key)
    assert spec is not None
    # A slow program is not an old one, so this does not ask for an update.
    return (
        f"{PROGRAMS[key].name} did not report its version within {timeout:.0f} seconds; "
        f"{spec.min_version} or newer is needed. A new start tries again; if this repeats, "
        f"run `{os.path.normpath(program)} --version` on that machine to see what holds it up."
    )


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
        return HARNESS_CLI_UNRESPONSIVE, slow_sentence(key, program, slow.timeout)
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
    if key == harness_install.COPILOT_KEY:
        if not harness_install.harness_cli_installed(key):
            return HARNESS_BINARY_MISSING, (
                f"{COPILOT_SDK_NAME} is not installed; it brings its own program. Run "
                f"`{_setup()}` on that machine to install it."
            )
        # The program that comes with the SDK is never too old; one that replaces it can be.
        named = os.environ.get("COPILOT_CLI_PATH", "").strip()
        if named and os.path.isfile(named):
            return program_state(COPILOT_CLI_KEY, named)
    return True, None


def _current(harness: str | None) -> str | None:
    """Return *harness* in the spelling that the common registry lists."""
    former = {
        "native-claude": "claude-native",
        "native-codex": "codex-native",
        "claude_sdk": "claude-sdk",
    }
    return former.get(harness or "", harness)


def configured_program(harness: str) -> str | None:
    """Return the Claude Code or Codex that the config names for *harness*, if it exists.

    The Claude SDK starts none that only the config names.
    """
    from omnigent.config import load_effective_config
    from omnigent.harness_entries import harness_entry
    from omnigent.onboarding.harness_readiness import native_harness_terminal_supported

    harness = _current(harness) or harness
    entry = harness_entry(harness)
    if entry is None or entry.program not in ("claude", "codex") or harness == "claude-sdk":
        return None
    if entry.kind == "terminal" and not native_harness_terminal_supported(harness):
        return None
    named = config_harness_path_override(harness, load_effective_config())
    return resolve_cli_binary(named) if named and named != entry.program else None


def configured_program_state(harness: str) -> _State | None:
    """Return the state of *harness* when the config names its program, else ``None``."""
    from omnigent.harness_entries import harness_entry

    harness = _current(harness) or harness
    program = configured_program(harness)
    entry = harness_entry(harness)
    if program is None or entry is None:
        return None
    key = next(k for k, p in PROGRAMS.items() if p.harness == entry.program)
    state, sentence = program_state(key, program)
    if state is True:
        # The Codex terminal shows this program; its app server is the usual one.
        return key_state(key) if harness == "codex-native" else (state, sentence)
    if key == OPENAI_FAMILY:
        sentence = (
            f"{sentence} It is the one that `harness.{harness}.command` in config.yaml names."
        )
    return state, sentence


def harness_state(harness: str | None) -> _State:
    """Return whether this host can start *harness*, and why not.

    ``(True, None)`` also stands for a harness outside the common rule.
    """
    from omnigent.config import load_effective_config
    from omnigent.harness_entries import harness_entry
    from omnigent.onboarding.fork_acp_readiness import acp_start
    from omnigent.onboarding.harness_readiness import native_harness_terminal_supported

    harness = _current(harness)
    entry = harness_entry(harness)
    if harness is None or entry is None:
        return True, None
    if entry.kind == "acp":
        start = acp_start(harness)
        return start.state, start.reason
    if entry == ("copilot", "headless"):
        return key_state(harness_install.COPILOT_KEY)
    # Without tmux or psmux that comes first, and upstream's hint names it.
    if entry.kind == "terminal" and not native_harness_terminal_supported(harness):
        return True, None
    # Copilot's own check judges another program that only the terminal's config names.
    if entry == ("copilot", "terminal") and not resolve_harness_path("copilot"):
        named = config_harness_path_override("copilot-native", load_effective_config())
        if named not in (None, COPILOT_CLI.program):
            return True, None
    if configured := configured_program_state(harness):
        return configured
    key = next(k for k, p in PROGRAMS.items() if p.harness == entry.program)
    # Without a program of the host the Claude SDK runs the one that comes with it.
    if entry == ("claude", "headless") and harness_install.harness_cli_binary(key) is None:
        return True, None
    return key_state(key)


def harness_sentence(harness: str | None) -> str | None:
    """Return why this host cannot start *harness*, or ``None``."""
    return harness_state(harness)[1]


def version_refusal(harness: str | None) -> str | None:
    """Return why the version of its program forbids a start of *harness*, or ``None``."""
    state, sentence = harness_state(harness)
    return sentence if state in VERSION_STATES else None
