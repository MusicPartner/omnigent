"""Readiness and install of native Copilot (``copilot-native``), GitHub Copilot's own terminal.

It runs the same program as the ``acp:copilot-cli`` agent, so both share one install key.
The readiness card and the start of the terminal ask that program for its version here.
Registered through ``omnigent/_fork/copilot_harness_install.py``.
"""

from __future__ import annotations

import os
import re
import subprocess
import time

import click
from packaging.version import Version

from omnigent.harness_availability import (
    HARNESS_BINARY_MISSING,
    HARNESS_CLI_UNRESPONSIVE,
    HARNESS_VERSION_TOO_LOW,
    HarnessAvailability,
)

COPILOT_NATIVE_HARNESS = "copilot-native"
#: Every accepted spelling, as the readiness map lists them.
COPILOT_NATIVE_HARNESSES = frozenset(
    {COPILOT_NATIVE_HARNESS, "native-copilot", "github-copilot-native"}
)

_PATH_ENV = "OMNIGENT_COPILOT_PATH"
# The first version that runs a plugin's hooks in a folder that is not trusted.
_MIN_VERSION = "1.0.119"
# Read after the name: a notice in the output can hold another number. A preview has a suffix.
_VERSION_LINE = re.compile(
    r"^GitHub Copilot CLI (\d+\.\d+\.\d+(?:-[0-9A-Za-z]+(?:\.[0-9A-Za-z]+)*)?)\.?\s*$",
    re.MULTILINE,
)


def terminal_version(program: str, timeout: float, *, reuse: bool = True) -> str | None:
    """Return the version the terminal starts from *program*, ``None`` when it cannot be read.

    The terminal starts with ``--no-auto-update``, so a newer download beside the program
    does not count. A supported answer is kept like upstream's version checks: by the file,
    briefly, and until a readiness refresh.

    :param reuse: ``False`` asks the program itself. A launcher can stay the same file
        through a change of version, so a start never takes a kept answer.
    :raises subprocess.TimeoutExpired: when the program does not answer in *timeout* seconds.
    """
    from omnigent._fork.copilot_native_launch import _NO_AUTO_UPDATE
    from omnigent.inner._proc import run_isolated
    from omnigent.onboarding import harness_install as install

    signature = install._binary_signature(program)
    # An entry of its own: upstream's check of the same file runs the newest download.
    key = signature and (f"{program} {_NO_AUTO_UPDATE}", *signature[1:])
    with install._PROBE_CACHE_LOCK:
        cached = install._VERSION_PROBE_CACHE.get(key) if key and reuse else None
    if cached and time.monotonic() < cached[1]:
        return cached[0]
    try:
        answer = run_isolated(
            [program, _NO_AUTO_UPDATE, "--version"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout,
            cwd=install._cli_probe_cwd(),
        )
    except subprocess.TimeoutExpired:
        raise
    except (OSError, subprocess.SubprocessError):
        return None
    line = _VERSION_LINE.search(answer.stdout or "") if answer.returncode == 0 else None
    version = line[1] if line else None
    if key:
        with install._PROBE_CACHE_LOCK:
            # A refusal is not kept, so it ends with the update that it asks for.
            if version is None or update_advice(program, version):
                install._VERSION_PROBE_CACHE.pop(key, None)
            else:
                expires = time.monotonic() + install._VERSION_PROBE_CACHE_TTL_S
                install._VERSION_PROBE_CACHE[key] = (version, expires)
    return version


def update_advice(program: str, version: str | None) -> str | None:
    """Return what to tell the person when the terminal cannot run *version*, else ``None``."""
    if version is not None:
        number, _, preview = version.partition("-")
        # A preview counts by its number; one of the minimum itself was built before it.
        if (Version(number), not preview) >= (Version(_MIN_VERSION), True):
            return None
    found = f"{version} is too old for the terminal" if version else "did not report its version"
    named = f", or remove OMNIGENT_COPILOT_PATH, which names {program}"
    return (
        f"GitHub Copilot {found}; {_MIN_VERSION} or newer is needed. Run "
        f"'copilot --no-auto-update update'{named if os.environ.get(_PATH_ENV) else ''}"
    )


def installed_terminal() -> tuple[str | None, str | None] | None:
    """Return the version the terminal runs and :func:`update_advice` for it.

    ``None`` without an installed program, ``(None, None)`` when it does not answer in time.
    """
    from omnigent.harnesses.copilot_native.main import resolve_copilot_executable
    from omnigent.onboarding.harness_install import READINESS_CLI_PROBE_TIMEOUT_S

    try:
        program = resolve_copilot_executable()
    except click.ClickException:
        return None
    try:
        version = terminal_version(program, READINESS_CLI_PROBE_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        return None, None
    return version, update_advice(program, version)


def installed_update_advice() -> str | None:
    """Return what to do when the terminal cannot run the installed program, else ``None``."""
    terminal = installed_terminal()
    return terminal[1] if terminal else None


def copilot_native_availability() -> HarnessAvailability:
    """Whether the launch finds a program the terminal can run: on ``PATH``, or named.

    An ``acp:`` entry of the person does not count.
    """
    from omnigent.harnesses.copilot_native.main import resolve_copilot_executable
    from omnigent.onboarding.harness_install import READINESS_CLI_PROBE_TIMEOUT_S

    try:
        program = resolve_copilot_executable()
    except click.ClickException:
        return HARNESS_BINARY_MISSING
    try:
        version = terminal_version(program, READINESS_CLI_PROBE_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        return HARNESS_CLI_UNRESPONSIVE
    return HARNESS_VERSION_TOO_LOW if update_advice(program, version) else True
