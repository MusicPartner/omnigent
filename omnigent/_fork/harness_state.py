"""One lookup, one state and one sentence for the programs of the primary harnesses.

The rule is in ``omnigent/onboarding/fork_harness_state.py``. These wrappers give it to the
host's refusal, a sub-agent's refusal and the look-up of Codex for a terminal, and let a
launch ask a program for its version once.
"""

from __future__ import annotations

import contextvars
import dataclasses
import functools
import re
import subprocess
from typing import Any

from omnigent._fork.patches import Patch, register, replaces_upstream
from omnigent.errors import OmnigentError
from omnigent.harness_availability import (
    HARNESS_BINARY_MISSING,
    HARNESS_TMUX_UNAVAILABLE,
    HARNESS_VERSION_TOO_LOW,
)
from omnigent.harness_install_spec import HarnessInstallSpec
from omnigent.onboarding.fork_harness_minimums import CLAUDE_CODE_MIN_VERSION, CODEX_MIN_VERSION

_INSTALL = "omnigent.onboarding.harness_install"

# The server waits 10 seconds for the answer to a launch, and the runner starts in them too.
LAUNCH_PROBE_TIMEOUT_S = 5.0


class _Launch:
    """What each program answered during one launch; ``None`` once the launch is over."""

    def __init__(self) -> None:
        self.answers: dict[str, str | subprocess.TimeoutExpired | None] | None = {}


# ``asyncio.to_thread`` copies the context, so the probes in worker threads share it.
_LAUNCH: contextvars.ContextVar[_Launch | None] = contextvars.ContextVar(
    "fork_launch_probes", default=None
)


def _handle_launch(original: Any, _module: Any) -> Any:
    @functools.wraps(original)
    async def handle_launch(self: Any, frame: Any) -> Any:
        launch = _Launch()
        token = _LAUNCH.set(launch)
        try:
            return await original(self, frame)
        finally:
            # A task that the launch started keeps its context, but must probe anew.
            launch.answers = None
            _LAUNCH.reset(token)

    return handle_launch


def _version_string(original: Any, module: Any) -> Any:
    @functools.wraps(original)
    def _harness_cli_version_string(
        spec: Any,
        binary: str,
        timeout: float = module._DEFAULT_CLI_PROBE_TIMEOUT_S,
        *,
        raise_on_timeout: bool = False,
    ) -> str | None:
        from omnigent.onboarding.fork_harness_state import last_version, remember_version

        def read(limit: float, *, raise_on_timeout: bool) -> str | None:
            file = module._binary_signature(binary)
            version = original(spec, binary, limit, raise_on_timeout=raise_on_timeout)
            remember_version(file, version)
            return version

        launch = _LAUNCH.get()
        answers = launch.answers if launch else None
        if answers is None:
            return read(timeout, raise_on_timeout=raise_on_timeout)
        if binary not in answers:
            try:
                answers[binary] = read(min(timeout, LAUNCH_PROBE_TIMEOUT_S), raise_on_timeout=True)
            except subprocess.TimeoutExpired as slow:
                # A start counts what the same file said before.
                answers[binary] = last_version(binary) or slow
        answer = answers[binary]
        if not isinstance(answer, subprocess.TimeoutExpired):
            return answer
        if raise_on_timeout:
            raise answer
        return None

    return _harness_cli_version_string


def _cli_binary(original: Any, module: Any) -> Any:
    @functools.wraps(original)
    def harness_cli_binary(key: str) -> str | None:
        from omnigent.onboarding.fork_harness_state import COPILOT_CLI_KEY, named_command

        # Copilot's own look-up, a layer below, reads the variable too.
        named = None if key == COPILOT_CLI_KEY else named_command(key)
        return module.resolve_cli_binary(named) if named else original(key)

    return harness_cli_binary


def _setup_hint(original: Any, _module: Any) -> Any:
    @functools.wraps(original)
    def harness_setup_hint(harness: str | None) -> str:
        from omnigent.onboarding.fork_harness_state import harness_sentence

        # The callers go on after the hint, or end it with a full stop of their own.
        return (harness_sentence(harness) or "").removesuffix(".") or original(harness)

    return harness_setup_hint


def _missing_cli(original: Any, _module: Any) -> Any:
    @functools.wraps(original)
    def missing_harness_cli(harness: str, timeout: float | None = None) -> Any:
        from omnigent.onboarding.fork_harness_state import (
            configured_program_state,
            version_refusal,
        )

        # A sub-agent's start, too, counts what a slow program said before.
        launch = None if _LAUNCH.get() else _Launch()
        token = _LAUNCH.set(launch) if launch else None
        try:
            if (configured := configured_program_state(harness)) and configured[0] is True:
                return None
            if (sentence := version_refusal(harness)) is None:
                # No program with a minimum was asked: upstream probes with its own limit.
                if launch and token and not launch.answers:
                    _LAUNCH.reset(token)
                    token = None
                return original(harness, timeout)
        finally:
            if token:
                _LAUNCH.reset(token)
        # A sub-agent's refusal quotes how to install the program; this one is there, but old.
        return HarnessInstallSpec(harness, harness, None, install_hint=sentence.removesuffix("."))

    return missing_harness_cli


def _is_configured(original: Any, _module: Any) -> Any:
    @functools.wraps(original)
    def harness_is_configured(harness: str) -> bool:
        from omnigent.onboarding.fork_harness_state import (
            configured_program_state,
            version_refusal,
        )

        # Upstream judges the program on PATH, also when the config names another one.
        if (configured := configured_program_state(harness)) is not None:
            return configured[0] is True
        # Upstream launches unverified when a program is slow, and never looks for the SDKs.
        return version_refusal(harness) is None and original(harness)

    return harness_is_configured


def _availability(original: Any, _module: Any) -> Any:
    @functools.wraps(original)
    def _harness_availability(canonical: str) -> Any:
        from omnigent.onboarding.fork_harness_state import VERSION_STATES, harness_state

        state = original(canonical)
        # Upstream reports only the credentials of the two SDKs.
        if canonical in ("claude-sdk", "copilot"):
            found = harness_state(canonical)[0]
            return found if found in VERSION_STATES else state
        return state

    return _harness_availability


def _configured_map(original: Any, _module: Any) -> Any:
    @functools.wraps(original)
    def configured_harness_map() -> dict[str, Any]:
        from omnigent.onboarding.fork_harness_state import (
            VERSION_STATES,
            configured_program_state,
        )

        listed = original()
        replaced = (*VERSION_STATES, HARNESS_BINARY_MISSING, False)
        for harness, state in listed.items():
            # A missing terminal multiplexer keeps precedence.
            if state == HARNESS_TMUX_UNAVAILABLE:
                continue
            found = configured_program_state(harness)
            if found and (found[0] is not True or state in replaced):
                listed[harness] = found[0]
        return listed

    return configured_harness_map


def _create_check(original: Any, _module: Any) -> Any:
    @functools.wraps(original)
    async def validate_create_harness_readiness(*, harness: str | None, **kwargs: Any) -> None:
        from omnigent.harness_entries import harness_entry
        from omnigent.onboarding.fork_harness_state import PROGRAMS

        try:
            await original(harness=harness, **kwargs)
        except OmnigentError as exc:
            entry = harness_entry(harness)
            names = {p.harness: p.name for p in PROGRAMS.values()}
            too_old = f"({HARNESS_VERSION_TOO_LOW})" in exc.message
            if not (too_old and entry and entry.program in names):
                raise
            raise OmnigentError(
                f"{names[entry.program]} is too old on that host. Settings > Harnesses shows "
                "the version found and needed.",
                code=exc.code,
            ) from exc

    return validate_create_harness_readiness


def _install_specs(original: Any, module: Any) -> Any:
    @functools.wraps(original)
    def _all_harness_install() -> dict[str, HarnessInstallSpec]:
        specs = original()
        for key, minimum in (
            (module.ANTHROPIC_FAMILY, CLAUDE_CODE_MIN_VERSION),
            (module.OPENAI_FAMILY, CODEX_MIN_VERSION),
        ):
            specs = {**specs, key: dataclasses.replace(specs[key], min_version=minimum)}
        return specs

    return _all_harness_install


def _parse_version(original: Any, _module: Any) -> Any:
    @functools.wraps(original)
    def _parse_harness_cli_version(text: str) -> str | None:
        # Copilot can print a notice first, which holds the number of another version.
        named = re.search(r"GitHub Copilot CLI (\S+)", text or "")
        return original(named[1] if named else text)

    return _parse_harness_cli_version


@replaces_upstream
def _find_codex_cli(original: Any, _module: Any) -> Any:
    @functools.wraps(original)
    def find_codex_cli() -> str | None:
        from omnigent.onboarding.harness_install import harness_cli_binary
        from omnigent.onboarding.provider_config import OPENAI_FAMILY

        return harness_cli_binary(OPENAI_FAMILY)

    return find_codex_cli


register(
    Patch(
        "omnigent.host.connect",
        "HostProcess._handle_launch",
        _handle_launch,
        "35f0ce17e69e7f18",
        "answer a launch before the server stops waiting: one version probe, with a short limit",
    )
)
register(
    Patch(
        _INSTALL,
        "_harness_cli_version_string",
        _version_string,
        "2a7c0f0fdcc935c7",
        "keep the answer of a program for the rest of the launch, also a failure",
    )
)
register(
    Patch(
        _INSTALL,
        "harness_cli_binary",
        _cli_binary,
        "f9b7bfa4124de7d2",
        "look up the Claude Code or Codex that a start runs, which a variable can name",
        # Below windows_codex, which prefers the program itself to its npm shim.
        layer=1,
    )
)
register(
    Patch(
        _INSTALL,
        "_parse_harness_cli_version",
        _parse_version,
        "ed8a9e88f1b78666",
        "read the version of Copilot after its name, not from a notice before it",
    )
)
register(
    Patch(
        _INSTALL,
        "harness_setup_hint",
        _setup_hint,
        "6196f7ce55ffbb31",
        "say which version was found, which is needed and what to do",
        # Above the hints of windows_harness_cli and acp_readiness.
        layer=2,
    )
)
register(
    Patch(
        _INSTALL,
        "missing_harness_cli",
        _missing_cli,
        "4d407fade7066381",
        "tell an agent whose sub-agent needs a newer program how to update it",
        # Above the check of acp_readiness.
        layer=1,
    )
)
register(
    Patch(
        _INSTALL,
        "_all_harness_install",
        _install_specs,
        "bb91af5520623931",
        "raise the oldest supported Claude Code and Codex",
        # Above the specs that copilot_harness_install adds.
        layer=1,
    )
)
register(
    Patch(
        "omnigent.onboarding.harness_readiness",
        "harness_is_configured",
        _is_configured,
        "979d741ab8bc4909",
        "refuse a start on a program that is too old or whose version nobody can read",
        # Above the answers of acp_readiness and copilot_harness_install.
        layer=2,
    )
)
register(
    Patch(
        "omnigent.onboarding.harness_readiness",
        "_harness_availability",
        _availability,
        "68278c96b6b52b3a",
        "report an SDK whose program of the host is too old",
        # Above the sign-in that copilot_login adds.
        layer=1,
    )
)
register(
    Patch(
        "omnigent.onboarding.harness_readiness",
        "configured_harness_map",
        _configured_map,
        "f65ba8eda3db5e8b",
        "list the state of the Claude Code or Codex that the config names",
        # Above the entries that copilot_harness_install adds.
        layer=2,
    )
)
register(
    Patch(
        "omnigent.server.routes._session_harness_readiness",
        "validate_create_harness_readiness",
        _create_check,
        "51f6393fb4598a2b",
        "say in plain words that a create is refused for an old program",
        # Above the words of acp_readiness and windows_harness_cli.
        layer=2,
    )
)
register(
    Patch(
        "omnigent.harnesses.codex_native.main",
        "_find_codex_cli",
        _find_codex_cli,
        "75a7f8b3f61f27a1",
        "look for the Codex that a session starts, which the variable can name",
    )
)
