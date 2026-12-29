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
        launch = _LAUNCH.get()
        answers = launch.answers if launch else None
        if answers is None:
            return original(spec, binary, timeout, raise_on_timeout=raise_on_timeout)
        if binary not in answers:
            limit = min(timeout, LAUNCH_PROBE_TIMEOUT_S)
            try:
                answers[binary] = original(spec, binary, limit, raise_on_timeout=True)
            except subprocess.TimeoutExpired as slow:
                answers[binary] = slow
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


def _missing_cli(original: Any, module: Any) -> Any:
    @functools.wraps(original)
    def missing_harness_cli(harness: str, timeout: float | None = None) -> Any:
        from omnigent.onboarding.fork_harness_state import PROGRAMS, harness_sentence

        spec = original(harness, timeout)
        key = module._all_harness_name_to_key().get(harness)
        if spec is None or key not in PROGRAMS or not module.harness_cli_binary(key):
            return spec
        # A sub-agent's refusal quotes how to install the program; this one is there, but old.
        hint = (harness_sentence(harness) or "").removesuffix(".")
        return dataclasses.replace(spec, package=None, install_hint=hint or spec.install_hint)

    return missing_harness_cli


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
        "omnigent.harnesses.codex_native.main",
        "_find_codex_cli",
        _find_codex_cli,
        "75a7f8b3f61f27a1",
        "look for the Codex that a session starts, which the variable can name",
    )
)
