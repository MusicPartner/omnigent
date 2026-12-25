"""Native Copilot reports a missing Copilot CLI and shares the CLI's install step.

Upstream gives ``copilot-native`` no install key, so a host without the CLI reads as ready.
The behaviour lives in ``omnigent/onboarding/fork_copilot_native.py``; the install wrappers
sit above those of ``copilot_harness_install``, which know the ``acp:copilot-cli`` key.
"""

from __future__ import annotations

import functools
from typing import Any

from omnigent._fork.patches import Patch, register

_INSTALL = "omnigent.onboarding.harness_install"


def _availability(original: Any, module: Any) -> Any:
    @functools.wraps(original)
    def _harness_availability_core(harness: str) -> Any:
        from omnigent.onboarding import fork_copilot_native as leaf

        canonical = module._canonical_harness(harness)
        # Without psmux upstream's own answer stands, whether the CLI is there or not.
        if canonical != leaf.COPILOT_NATIVE_HARNESS or (
            not module.native_harness_terminal_supported(canonical)
        ):
            return original(harness)
        return leaf.copilot_native_availability()

    return _harness_availability_core


def _name_to_key(original: Any, _module: Any) -> Any:
    @functools.wraps(original)
    def _all_harness_name_to_key() -> dict[str, str]:
        from omnigent.onboarding.fork_copilot_install import COPILOT_CLI_KEY
        from omnigent.onboarding.fork_copilot_native import COPILOT_NATIVE_HARNESSES

        return {**original(), **dict.fromkeys(COPILOT_NATIVE_HARNESSES, COPILOT_CLI_KEY)}

    return _all_harness_name_to_key


def _install_key(original: Any, _module: Any) -> Any:
    @functools.wraps(original)
    def ui_install_key(harness: str) -> str | None:
        from omnigent.onboarding.fork_copilot_install import COPILOT_CLI_KEY
        from omnigent.onboarding.fork_copilot_native import COPILOT_NATIVE_HARNESSES

        # Also on a Linux server: it runs one install per key for the Windows host.
        return COPILOT_CLI_KEY if harness in COPILOT_NATIVE_HARNESSES else original(harness)

    return ui_install_key


def _installable_harnesses(original: Any, _module: Any) -> Any:
    @functools.wraps(original)
    def ui_installable_harnesses() -> frozenset[str]:
        from omnigent.onboarding.fork_copilot_native import COPILOT_NATIVE_HARNESSES

        return original() | COPILOT_NATIVE_HARNESSES

    return ui_installable_harnesses


register(
    Patch(
        "omnigent.onboarding.harness_readiness",
        "_harness_availability_core",
        _availability,
        "ec8f325cdb7ddd6e",
        "report native Copilot as binary-missing when the Copilot CLI is not installed",
    )
)
for _attr, _factory, _fingerprint, _why in (
    (
        "_all_harness_name_to_key",
        _name_to_key,
        "0695b65fb5d05b8f",
        "native Copilot needs, installs and updates the Copilot CLI",
    ),
    (
        "ui_install_key",
        _install_key,
        "2522d91cf4ce7406",
        "one install task for native Copilot and the Copilot CLI agent",
    ),
    (
        "ui_installable_harnesses",
        _installable_harnesses,
        "0eaaf5248341d891",
        "allow the web to install the CLI of native Copilot",
    ),
):
    register(Patch(_INSTALL, _attr, _factory, _fingerprint, _why, layer=1))
