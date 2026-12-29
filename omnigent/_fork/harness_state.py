"""One lookup, one state and one sentence for the programs of the primary harnesses.

The rule is in ``omnigent/onboarding/fork_harness_state.py``. These wrappers give it to the
host's refusal, a sub-agent's refusal and the look-up of Codex for a terminal.
"""

from __future__ import annotations

import dataclasses
import functools
from typing import Any

from omnigent._fork.patches import Patch, register, replaces_upstream

_INSTALL = "omnigent.onboarding.harness_install"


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
        # Above windows_codex, whose choice of the program is in the common lookup too.
        layer=1,
    )
)
