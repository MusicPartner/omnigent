"""Fork install specs for the two Copilot harnesses, installable from the web.

Registered through ``omnigent/_fork/copilot_harness_install.py``. Two harnesses:

- ``copilot``: the Copilot SDK 2, the optional ``copilot`` pip extra, with its
  runtime. A leftover legacy ``github-copilot-sdk`` 1.x is never removed here:
  the web install and the terminal setup refuse with the same uninstall
  instruction.
- ``acp:copilot-cli``: the Copilot CLI behind the ACP agent. On Windows it is
  installed with winget (the same argv as the prerequisite check), elsewhere with
  npm like Codex. The agent needs no ``acp:`` config block: a host without one uses
  :func:`default_copilot_cli_agent`, and an entry in the config wins.
"""

from __future__ import annotations

import importlib
import json
import os
import shutil
import subprocess
import sys
import threading
from collections.abc import Iterable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from packaging.version import Version

from omnigent import _platform
from omnigent._platform import resolve_cli_binary
from omnigent.acp_builtin_agents import (
    COPILOT_CLI,
    NO_CONFIGURED_AGENT_KEY,
    builtin_started_by,
)
from omnigent.harness_availability import (
    HARNESS_BINARY_MISSING,
    HARNESS_NEEDS_AUTH,
    HARNESS_TMUX_UNAVAILABLE,
    HarnessAvailability,
)
from omnigent.harness_install_spec import HarnessInstallSpec
from omnigent.harness_startup_config import config_harness_path_override, resolve_harness_path
from omnigent.onboarding.copilot_auth import copilot_install_command, copilot_sdk_installed
from omnigent.onboarding.copilot_sdk_distribution import (
    COPILOT_LEGACY_DISTRIBUTION,
    COPILOT_SDK_DISTRIBUTION,
    copilot_legacy_sdk_installed,
    dist_version,
)
from omnigent.onboarding.fork_acp_readiness import acp_availability, read_acp_agents, which_program
from omnigent.onboarding.fork_copilot_names import COPILOT_ACP_NAME, COPILOT_NAME, COPILOT_SDK_NAME
from omnigent.onboarding.fork_harness_minimums import COPILOT_MIN_VERSION

if TYPE_CHECKING:
    from omnigent.onboarding.acp_auth import AcpAgentEntry
    from omnigent.onboarding.harness_install import HarnessInstallResult

# Harness ids and install keys. ``copilot`` is also the SDK key in harness_install.
COPILOT_SDK_KEY = "copilot"
COPILOT_CLI_SLUG = COPILOT_CLI.slug
COPILOT_CLI_KEY = f"acp:{COPILOT_CLI_SLUG}"
# With one of these the CLI asks a model provider of the person's own, without a sign-in.
_OWN_PROVIDER_VARIABLES = ("COPILOT_PROVIDER_", "COPILOT_PROVIDERS_CONFIG")
# Copilot's own terminal, in every spelling of the readiness map. It runs the same program as
# the ACP agent, so both share one install key.
COPILOT_NATIVE_HARNESS = "copilot-native"
COPILOT_NATIVE_HARNESSES = frozenset(
    {COPILOT_NATIVE_HARNESS, "native-copilot", "github-copilot-native"}
)

_COPILOT_CLI_BINARY = COPILOT_CLI.program
_COPILOT_CLI_WINGET_ID = "GitHub.Copilot"
# Both subprocesses must finish inside the server's 420 s reply window.
# The range of the ``copilot`` extra in pyproject.toml.
COPILOT_SDK_REQUIREMENT = f"{COPILOT_SDK_DISTRIBUTION}>=2,<3"
_WEB_INSTALL_TIMEOUT_S = 300.0
_WEB_RUNTIME_TIMEOUT_S = 100.0
# A runtime that is there already is used again.
_RUNTIME_COMMAND = [
    sys.executable,
    "-P",
    "-c",
    "from copilot._cli_download import download_cli; download_cli()",
]
_WEB_INSTALL_LOCK = threading.Lock()


def legacy_sdk_refusal() -> str | None:
    """Return what to do about a leftover legacy SDK before an install, if there is one."""
    if not copilot_legacy_sdk_installed():
        return None
    # The extra install would leave the legacy package beside SDK 2, so offer no install.
    return f"Run `pip uninstall {COPILOT_LEGACY_DISTRIBUTION}` first, then reinstall"


def cache_copilot_runtime() -> None:
    """Download the SDK 2 runtime now so the first turn does not wait on it.

    Best effort: a failed download (offline, proxy) is retried by the SDK on the
    first turn, so failures are ignored here. ``-P`` keeps a ``copilot/`` folder in
    the current directory from shadowing the installed package.
    """
    try:
        subprocess.run(_RUNTIME_COMMAND, check=False, timeout=600)
    except (OSError, subprocess.TimeoutExpired):
        return


def copilot_sdk_install_spec() -> HarnessInstallSpec:
    """Return the install spec for the Copilot SDK extra.

    :returns: A spec without a command: :func:`install_copilot_sdk_for_host` installs it.
        The ``binary`` is a distribution name, not a PATH command, so presence comes
        from :func:`copilot_sdk_is_installed`.
    """
    return HarnessInstallSpec(
        COPILOT_SDK_NAME,
        # A distribution name; the spec's binary is never resolved on PATH.
        COPILOT_SDK_DISTRIBUTION,
        package=None,
    )


def other_version_refusal(args: Iterable[str]) -> str | None:
    """Return why Copilot is not started with *args*, when one of them can choose its version."""
    for given in args:
        argument = given.partition("=")[0]
        if argument in ("--prefer-version", "--no-auto-update"):
            return (
                f"GitHub Copilot's argument {argument} can start another version than the one "
                "that Omnigent checks for support of its policies. Remove it, then start the "
                "session again."
            )
    return None


def copilot_cli_install_spec() -> HarnessInstallSpec:
    """Return the install spec for the Copilot CLI behind ``acp:copilot-cli``.

    :returns: On Windows, a winget install command; elsewhere, its npm package.
    """
    if _platform.IS_WINDOWS:
        from omnigent.windows_prerequisites import winget_argv

        return HarnessInstallSpec(
            COPILOT_NAME,
            _COPILOT_CLI_BINARY,
            package=None,
            min_version=COPILOT_MIN_VERSION,
            install_command=tuple(winget_argv("install", _COPILOT_CLI_WINGET_ID)),
            install_hint=f"winget install {_COPILOT_CLI_WINGET_ID}",
        )
    return HarnessInstallSpec(
        COPILOT_NAME,
        _COPILOT_CLI_BINARY,
        package=COPILOT_CLI.package,
        min_version=COPILOT_MIN_VERSION,
    )


def fork_install_specs() -> dict[str, HarnessInstallSpec]:
    """Return the Copilot install specs keyed by install key."""
    return {
        COPILOT_SDK_KEY: copilot_sdk_install_spec(),
        COPILOT_CLI_KEY: copilot_cli_install_spec(),
    }


def fork_name_to_key() -> dict[str, str]:
    """Map the Copilot CLI harness id to its install key, so readiness gates on its binary."""
    return {COPILOT_CLI_KEY: COPILOT_CLI_KEY}


def copilot_cli_path(path: str | None = None) -> str | None:
    """Return the Copilot CLI that a start runs, or ``None``; VS Code's launcher is not one.

    ``OMNIGENT_COPILOT_PATH`` names it, else it is the installed one.

    :param path: Search path to use instead of this process's ``PATH``.
    """
    named = resolve_harness_path(COPILOT_SDK_KEY)
    return resolve_cli_binary(
        named or _COPILOT_CLI_BINARY, which=lambda name: which_program(name, path)
    )


def configured_terminal_program() -> str | None:
    """Return what ``harness.copilot-native.command`` names, or ``None``; the variable wins."""
    from omnigent.config import load_effective_config

    if resolve_harness_path(COPILOT_SDK_KEY):
        return None
    # A project's config cannot name a program, so this is the person's own.
    return config_harness_path_override(COPILOT_NATIVE_HARNESS, load_effective_config())


def copilot_terminal_path(path: str | None = None) -> str | None:
    """Return the program that the terminal starts, or ``None``; only it has a config command.

    :param path: Search path to use instead of this process's ``PATH``.
    """
    command = configured_terminal_program()
    if command is None or command == _COPILOT_CLI_BINARY:
        return copilot_cli_path(path)
    return shutil.which(command, path=path)


def configured_terminal_state() -> tuple[HarnessAvailability, str | None] | None:
    """Return the state and sentence of the terminal's configured program.

    ``None`` without one: the terminal then starts the program that ACP starts too.
    """
    from omnigent.onboarding.fork_harness_state import program_state

    command = configured_terminal_program()
    if command is None:
        return None
    program = copilot_terminal_path()
    if program is None:
        return HARNESS_BINARY_MISSING, (
            f"{COPILOT_NAME} was not found: harness.copilot-native.command in the configuration "
            f"names {command}. Correct or remove it."
        )
    return program_state(COPILOT_CLI_KEY, program)


def default_copilot_cli_agent() -> AcpAgentEntry | None:
    """Return the Copilot CLI agent of a host whose config names none, if it has the CLI.

    The command carries the resolved path, because an install made while the host
    runs is not on its ``PATH`` yet.
    """
    from omnigent.native.shell import shell_join
    from omnigent.onboarding.acp_auth import AcpAgentEntry

    path = copilot_cli_path()
    if path is None:
        return None
    # The policy hook and the privacy switch know the agent by the name of its program. The
    # start finds the one that the variable names behind the plain name.
    if Path(path).stem.lower() != _COPILOT_CLI_BINARY:
        path = _COPILOT_CLI_BINARY
    return AcpAgentEntry(
        slug=COPILOT_CLI_SLUG,
        name=COPILOT_ACP_NAME,
        command=shell_join([path, *COPILOT_CLI.args]),
        workspace_file_mentions=True,
    )


def configured_copilot_cli_agent() -> AcpAgentEntry | None:
    """Return the config's own Copilot CLI entry, or ``None``."""
    from omnigent.onboarding.acp_auth import acp_agents

    return next((agent for agent in acp_agents() if agent.slug == COPILOT_CLI_SLUG), None)


def _uses_the_cli_sign_in(entry: AcpAgentEntry) -> bool:
    """Whether *entry* starts the Copilot CLI with no model provider or token of its own.

    The entry names variables, and only one that a runner gets with a value reaches the CLI.
    """
    from omnigent._fork.acp_launch_settings import runner_env
    from omnigent.onboarding.copilot_auth import COPILOT_TOKEN_ENV_VARS

    start = builtin_started_by(entry.command)
    if start is None or start[0] is not COPILOT_CLI:
        return False
    env = runner_env()
    # Windows variable names ignore case, and the copy of the environment holds them in capitals.
    given = [
        name.upper()
        for name in entry.env_passthrough
        if env.get(name.upper() if os.name == "nt" else name)
    ]
    return not any(
        name in COPILOT_TOKEN_ENV_VARS or name.startswith(_OWN_PROVIDER_VARIABLES)
        for name in given
    )


def fork_readiness(harnesses: dict[str, Any]) -> dict[str, Any]:
    """Report the Copilot CLI agent, a missing sign-in of the CLI, and missing runtimes."""
    from omnigent.onboarding.copilot_cli_login import copilot_program_login

    ready = acp_availability(COPILOT_CLI_KEY)
    harnesses = {**harnesses, COPILOT_CLI_KEY: ready}
    if ready is True and harnesses.get("acp", True) is not True:
        harnesses["acp"] = True
        # An agent that names no ACP agent starts the first one in the config, if any. The
        # host's quick check would take a False for a program that may have come.
        harnesses[NO_CONFIGURED_AGENT_KEY] = True
    # An unreadable block is reported by the availability check, and has no agent to mark.
    agents = read_acp_agents() or {}
    own = {harness: _uses_the_cli_sign_in(agent) for harness, agent in agents.items()}
    signs_in = {**dict.fromkeys(COPILOT_NATIVE_HARNESSES, True), COPILOT_CLI_KEY: True, **own}
    # As for the other terminals, a missing sign-in is said before a missing tmux.
    runs = [
        harness
        for harness, state in harnesses.items()
        if state in (True, HARNESS_TMUX_UNAVAILABLE) and signs_in.get(harness)
    ]
    if runs and copilot_program_login() is None:
        harnesses |= dict.fromkeys(runs, HARNESS_NEEDS_AUTH)
    if COPILOT_SDK_KEY in harnesses and not copilot_sdk_is_installed():
        harnesses[COPILOT_SDK_KEY] = HARNESS_BINARY_MISSING
    elif harnesses.get(COPILOT_SDK_KEY) is False:
        harnesses[COPILOT_SDK_KEY] = HARNESS_NEEDS_AUTH
    return harnesses


def fork_installable_harnesses() -> frozenset[str]:
    """Return the Copilot harness ids the server allowlist accepts."""
    return frozenset({COPILOT_SDK_KEY, COPILOT_CLI_KEY})


def fork_install_key(harness: str) -> str | None:
    """Return the host install key for a Copilot harness id it can install, else ``None``."""
    return harness if harness in fork_installable_harnesses() else None


def copilot_sdk_program() -> str | None:
    """Return the program that the SDK starts, or ``None`` before its download.

    This asks what the SDK asks before a start. ``get_cached_cli_path`` also wants a copy that a
    chat's own download doesn't make.
    """
    if not copilot_sdk_installed():
        return None
    try:
        from copilot import _cli_download as sdk

        folder = sdk.get_cache_dir(sdk.CLI_VERSION) / "prebuilds" / sdk.get_runtime_platform()
        name = "copilot-runtime.exe" if sys.platform == "win32" else "copilot-runtime"
        return str(folder / name) if sdk._runtime_bundle_is_complete(folder, name) else None
    # The SDK raises a RuntimeError on a system that it doesn't support.
    # AttributeError: these names of the SDK are private and can go.
    except (AttributeError, ImportError, OSError, RuntimeError):
        return None


def copilot_sdk_is_installed() -> bool:
    """Check for a usable SDK and its downloaded program without downloading anything."""
    return copilot_sdk_program() is not None


def copilot_sdk_version() -> tuple[str | None, None]:
    """Return the installed SDK version, or ``None`` when the SDK is not installed."""
    if not copilot_sdk_installed():
        return None, None
    return dist_version(COPILOT_SDK_DISTRIBUTION), None


def update_copilot_cli(program: str) -> HarnessInstallResult:
    """Let *program* update itself, and return whether it can start now."""
    from omnigent.onboarding import harness_install as install
    from omnigent.onboarding.fork_harness_state import program_state

    try:
        returncode, stderr = install._run_installer(
            [program, "update"], timeout=_WEB_INSTALL_TIMEOUT_S
        )
    except subprocess.TimeoutExpired:
        return install.HarnessInstallResult(
            False, f"the update timed out after {_WEB_INSTALL_TIMEOUT_S:.0f}s"
        )
    except OSError as exc:
        return install.HarnessInstallResult(False, f"the update could not run: {exc}")
    install.invalidate_harness_probe_caches()
    if returncode:
        return install.HarnessInstallResult(
            False, install._installer_failure_reason(returncode, stderr)
        )
    state, sentence = program_state(COPILOT_CLI_KEY, program)
    return install.HarnessInstallResult(state is True, sentence)


def _install_sdk_extra() -> bool:
    """Run the extra install within the web's time limit; return whether the SDK is present."""
    try:
        subprocess.run(copilot_install_command(), check=False, timeout=_WEB_INSTALL_TIMEOUT_S)
    except (OSError, subprocess.TimeoutExpired):
        return False
    importlib.invalidate_caches()
    return copilot_sdk_installed()


def newest_copilot_sdk_version(timeout_s: float) -> str:
    """Return the SDK version that an install in this environment would get now.

    :raises OSError: When the installer cannot be run or does not answer in time.
    :raises ValueError: When it names no release of SDK 2.
    """
    uv = shutil.which("uv")
    if uv:
        command = [uv, "pip", "compile", "-", "--python", sys.executable]
        command += ["--no-deps", "--no-header", "--no-annotate"]
    else:
        command = [sys.executable, "-P", "-m", "pip", "install", COPILOT_SDK_REQUIREMENT]
        command += ["--dry-run", "--quiet", "--no-deps", "--ignore-installed", "--report", "-"]
    try:
        answer = subprocess.run(
            command,
            input=COPILOT_SDK_REQUIREMENT if uv else None,
            capture_output=True,
            text=True,
            check=True,
            timeout=timeout_s,
        ).stdout
    except subprocess.SubprocessError as exc:
        raise OSError("the package installer did not answer") from exc
    if uv:
        found = [line.partition("==")[2].strip() for line in answer.splitlines() if "==" in line]
    else:
        found = [item["metadata"]["version"] for item in json.loads(answer).get("install", [])]
    for text in found:
        version = Version(text)
        if version.major == 2 and not version.is_prerelease:
            return text
    raise ValueError("the package installer named no release of SDK 2")


def _upgrade_sdk() -> bool:
    """Bring an installed SDK to the newest release of its range; return whether that ran."""
    uv = shutil.which("uv")
    if uv:
        command = [uv, "pip", "install", "--python", sys.executable]
        command += ["--upgrade-package", COPILOT_SDK_DISTRIBUTION]
    else:
        command = [sys.executable, "-P", "-m", "pip", "install", "--upgrade"]
    try:
        subprocess.run(
            [*command, COPILOT_SDK_REQUIREMENT], check=True, timeout=_WEB_INSTALL_TIMEOUT_S
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return True


def _forget_loaded_sdk() -> None:
    """Make the next import read the SDK on disk, which names the runtime it needs."""
    for name in [name for name in sys.modules if name.partition(".")[0] == "copilot"]:
        del sys.modules[name]
    importlib.invalidate_caches()


def install_copilot_sdk_for_host(*, update: bool = False) -> HarnessInstallResult:
    """Install the Copilot SDK extra for a web install or update request.

    A legacy SDK is never removed. A concurrent install is refused while the
    package and its runtime are being prepared.

    :returns: Success only when the SDK is present and its runtime is cached.
    """
    from omnigent.onboarding.harness_install import HarnessInstallResult

    if refusal := legacy_sdk_refusal():
        return HarnessInstallResult(False, refusal)
    if not _WEB_INSTALL_LOCK.acquire(blocking=False):
        return HarnessInstallResult(False, "GitHub Copilot (SDK) is already being installed.")
    try:
        if copilot_sdk_is_installed() and not update:
            return HarnessInstallResult(True, None)
        if not copilot_sdk_installed():
            if not _install_sdk_extra():
                return HarnessInstallResult(
                    False, "GitHub Copilot (SDK) could not be installed. See the log on the host."
                )
        else:
            before = dist_version(COPILOT_SDK_DISTRIBUTION)
            upgraded = _upgrade_sdk()
            if dist_version(COPILOT_SDK_DISTRIBUTION) != before:
                _forget_loaded_sdk()
            # A plain install goes on: the SDK that is there may only lack its runtime.
            if update and not upgraded:
                return HarnessInstallResult(
                    False, "GitHub Copilot (SDK) could not be updated. See the log on the host."
                )
        try:
            subprocess.run(
                _RUNTIME_COMMAND,
                check=True,
                timeout=_WEB_RUNTIME_TIMEOUT_S,
            )
        except (OSError, subprocess.SubprocessError):
            return HarnessInstallResult(
                False,
                "GitHub Copilot (SDK) could not download its runtime. See the log on the host.",
            )
        if not copilot_sdk_is_installed():
            return HarnessInstallResult(
                False, "GitHub Copilot (SDK) is installed, but its runtime is missing. Try again."
            )
        return HarnessInstallResult(True, None)
    finally:
        _WEB_INSTALL_LOCK.release()
