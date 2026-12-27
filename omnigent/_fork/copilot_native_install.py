"""Native Copilot reports a missing or too old program and shares the CLI's install step.

Upstream gives ``copilot-native`` no install key, so a host without the program reads as ready.
The behaviour lives in ``omnigent/onboarding/fork_copilot_native.py``; the install wrappers
sit above those of ``copilot_harness_install``, which know the ``acp:copilot-cli`` key.
"""

from __future__ import annotations

import dataclasses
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


def _setup_hint(original: Any, _module: Any) -> Any:
    @functools.wraps(original)
    def harness_setup_hint(harness: str | None) -> str:
        from omnigent.onboarding import fork_copilot_native as leaf
        from omnigent.onboarding.harness_readiness import native_harness_terminal_supported

        # Without psmux that comes first, and upstream's hint names it.
        if (
            harness in leaf.COPILOT_NATIVE_HARNESSES
            and native_harness_terminal_supported(leaf.COPILOT_NATIVE_HARNESS)
            and (advice := leaf.installed_update_advice())
        ):
            return advice
        return original(harness)

    return harness_setup_hint


def _report_row(original: Any, _module: Any) -> Any:
    @functools.wraps(original)
    def _probe_harness(key: str, spec: Any) -> Any:
        from omnigent.onboarding import fork_copilot_native as leaf
        from omnigent.onboarding.fork_copilot_install import COPILOT_CLI_KEY

        row = original(key, spec)
        if key != COPILOT_CLI_KEY or row.cannot_start:
            return row
        refusal = leaf.installed_refusal()
        if refusal is None:
            return row
        version, advice = refusal
        # The cards of both agents of this program show the row, so it names the one it is about.
        reason = f"the GitHub Copilot terminal, because {advice}."
        # The row's own version is the newest download, which the terminal does not start.
        return dataclasses.replace(row, cannot_start=reason, installed_version=version)

    return _probe_harness


def _install_request(original: Any, module: Any) -> Any:
    @functools.wraps(original)
    def _handle_install_harness(self: Any, frame: Any) -> Any:
        from omnigent.onboarding import fork_copilot_native as leaf

        # Upstream answers that an installed program is done, whatever its version.
        if frame.harness in leaf.COPILOT_NATIVE_HARNESSES and (
            advice := leaf.installed_update_advice()
        ):
            return module.HostInstallHarnessResultFrame(
                request_id=frame.request_id, status="failed", error=f"{advice}."
            )
        return original(self, frame)

    return _handle_install_harness


register(
    Patch(
        "omnigent.onboarding.harness_readiness",
        "_harness_availability_core",
        _availability,
        "ec8f325cdb7ddd6e",
        "report native Copilot as binary-missing or version-too-low when it cannot start",
    )
)
register(
    Patch(
        _INSTALL,
        "harness_setup_hint",
        _setup_hint,
        "6196f7ce55ffbb31",
        "give the update advice where the host refuses a too old native Copilot",
        # Above the hints of windows_harness_cli and acp_readiness.
        layer=2,
    )
)
register(
    Patch(
        "omnigent.onboarding.harness_report",
        "_probe_harness",
        _report_row,
        None,
        "say on the Settings card why the terminal of native Copilot cannot start",
    )
)
register(
    Patch(
        "omnigent.host.connect",
        "HostProcess._handle_install_harness",
        _install_request,
        "5654fa4d89199225",
        "answer Settings' update button of native Copilot with the advice, not with done",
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
