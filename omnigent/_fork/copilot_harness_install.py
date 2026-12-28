"""Make GitHub Copilot installable from the web and terminal setup, in all three forms.

The install route, host frame and web dialogs already serve ``harness_install``
for npm and key-auth CLIs. These wrappers add the two Copilot harnesses to the
allowlist, install specs, readiness and probes; their behaviour lives in
``omnigent/onboarding/fork_copilot_install.py``.

The Copilot CLI agent needs no ``acp:`` config block: the ACP registry and the launch check
fall back to the built-in entry.

Upstream's SDK check and install accept any ``copilot`` package; the last wrappers make
them, and the terminal prompt, tell SDK 2 from a leftover SDK 1.x.

Upstream gives ``copilot-native`` no install key, so a host without the program reads as ready.
It shares the key of the Copilot CLI agent, and reports a missing or too old program; that
behaviour lives in ``omnigent/onboarding/fork_copilot_native.py``.
"""

from __future__ import annotations

import dataclasses
import functools
from typing import Any

from omnigent._fork.patches import Patch, register

_INSTALL = "omnigent.onboarding.harness_install"


def _leaf() -> Any:
    from omnigent.onboarding import fork_copilot_install

    return fork_copilot_install


def _native_harnesses() -> frozenset[str]:
    from omnigent.onboarding.fork_copilot_native import COPILOT_NATIVE_HARNESSES

    return COPILOT_NATIVE_HARNESSES


def _installable_harnesses(original: Any, _module: Any) -> Any:
    def ui_installable_harnesses() -> frozenset[str]:
        return original() | _leaf().fork_installable_harnesses() | _native_harnesses()

    return ui_installable_harnesses


def _install_key(original: Any, _module: Any) -> Any:
    def ui_install_key(harness: str) -> str | None:
        # Also on a Linux server: it runs one install per key for the Windows host.
        if harness in _native_harnesses():
            return _leaf().COPILOT_CLI_KEY
        return original(harness) or _leaf().fork_install_key(harness)

    return ui_install_key


def _all_install_specs(original: Any, _module: Any) -> Any:
    def _all_harness_install() -> dict[str, Any]:
        return {**original(), **_leaf().fork_install_specs()}

    return _all_harness_install


def _all_name_to_key(original: Any, _module: Any) -> Any:
    def _all_harness_name_to_key() -> dict[str, str]:
        native = {harness: _leaf().COPILOT_CLI_KEY for harness in _native_harnesses()}
        return {**original(), **_leaf().fork_name_to_key(), **native}

    return _all_harness_name_to_key


def _configured_map(original: Any, _module: Any) -> Any:
    def configured_harness_map() -> dict[str, Any]:
        return _leaf().fork_readiness(original())

    return configured_harness_map


def _try_install(original: Any, _module: Any) -> Any:
    def try_install_harness_cli(key: str, **kwargs: Any) -> Any:
        if key == _leaf().COPILOT_SDK_KEY:
            return _leaf().install_copilot_sdk_for_host()
        return original(key, **kwargs)

    return try_install_harness_cli


def _cli_binary(original: Any, _module: Any) -> Any:
    def harness_cli_binary(key: str) -> str | None:
        if key == _leaf().COPILOT_CLI_KEY:
            return _leaf().copilot_cli_path()
        return original(key)

    return harness_cli_binary


def _cli_installed(original: Any, _module: Any) -> Any:
    def harness_cli_installed(key: str, *args: Any, **kwargs: Any) -> bool:
        if key == _leaf().COPILOT_SDK_KEY:
            return _leaf().copilot_sdk_is_installed()
        return original(key, *args, **kwargs)

    return harness_cli_installed


def _cli_version(original: Any, _module: Any) -> Any:
    def harness_cli_version(key: str) -> tuple[str | None, str | None]:
        if key == _leaf().COPILOT_SDK_KEY:
            return _leaf().copilot_sdk_version()
        return original(key)

    return harness_cli_version


def _setup_steps(original: Any, module: Any) -> Any:
    @functools.wraps(original)
    def ui_setup_steps(harness: str) -> list[Any]:
        leaf = _leaf()
        if harness != leaf.COPILOT_CLI_KEY:
            return original(harness)
        # The server's platform says nothing about the host, which refuses off Windows.
        display = leaf.copilot_cli_install_spec().display
        return [
            module.SetupStep(
                kind="install",
                title=f"Install {display}",
                detail=f"We'll install {display} on the host for you.",
                action="install",
                command=None,
                status_key="installed",
            )
        ]

    return ui_setup_steps


def _harness_is_configured(original: Any, _module: Any) -> Any:
    @functools.wraps(original)
    def harness_is_configured(harness: str) -> bool:
        return original(harness) or (
            harness == "acp" and _leaf().acp_availability(_leaf().COPILOT_CLI_KEY) is True
        )

    return harness_is_configured


def _resolve_acp_agent(original: Any, _module: Any) -> Any:
    @functools.wraps(original)
    def resolve_acp_agent(slug: str, config: dict[str, object] | None = None) -> Any:
        agent = original(slug, config)
        if agent is None and slug == _leaf().COPILOT_CLI_SLUG:
            return _leaf().default_copilot_cli_agent()
        return agent

    return resolve_acp_agent


def _file_mentions(original: Any, _module: Any) -> Any:
    @functools.wraps(original)
    def acp_file_mentions_map(config: dict[str, object]) -> dict[str, bool]:
        mentions = original(config)
        if _leaf().offers_copilot_cli():
            mentions.setdefault(_leaf().COPILOT_CLI_KEY, True)
        return mentions

    return acp_file_mentions_map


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
        if key != COPILOT_CLI_KEY or (terminal := leaf.installed_terminal()) is None:
            return row
        version, advice = terminal
        shown = (version, f"{advice}." if advice else None)
        # The row is the ACP agent's, which runs the newest download. The terminal does not.
        if shown == (row.installed_version, row.cannot_start):
            return row
        return dataclasses.replace(row, terminal=shown)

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


def _sdk_installed(original: Any, _module: Any) -> Any:
    from omnigent.onboarding.copilot_sdk_distribution import copilot_sdk2_is_the_only_sdk

    @functools.wraps(original)
    def copilot_sdk_installed() -> bool:
        return copilot_sdk2_is_the_only_sdk() and original()

    return copilot_sdk_installed


def _install_sdk(original: Any, _module: Any) -> Any:
    @functools.wraps(original)
    def install_copilot_sdk() -> bool:
        installed = original()
        if installed:
            _leaf().cache_copilot_runtime()
        return installed

    return install_copilot_sdk


def _install_prompt(original: Any, _module: Any) -> Any:
    @functools.wraps(original)
    def _prompt_install_copilot() -> str | None:
        refusal = _leaf().legacy_sdk_refusal()
        return f"✗ {refusal}" if refusal else original()

    return _prompt_install_copilot


for _attr, _factory, _fingerprint, _why in (
    (
        "ui_installable_harnesses",
        _installable_harnesses,
        "0eaaf5248341d891",
        "allow the web to install the Copilot SDK, and the CLI of the other two forms",
    ),
    (
        "ui_install_key",
        _install_key,
        "2522d91cf4ce7406",
        "resolve the Copilot harness ids to their install keys, one for both forms of the CLI",
    ),
    (
        "_all_harness_install",
        _all_install_specs,
        "bb91af5520623931",
        "add the Copilot SDK and Copilot CLI install specs",
    ),
    (
        "_all_harness_name_to_key",
        _all_name_to_key,
        "0695b65fb5d05b8f",
        "gate the readiness of both forms of the Copilot CLI on its binary on PATH",
    ),
    (
        "harness_cli_binary",
        _cli_binary,
        "f9b7bfa4124de7d2",
        "do not take VS Code's copilot launcher for an installed Copilot CLI",
    ),
    (
        "harness_cli_installed",
        _cli_installed,
        "78e1c28e88371d73",
        "report the Copilot SDK installed from the SDK import, not a binary",
    ),
    (
        "harness_cli_version",
        _cli_version,
        "1b5f296d4e09120e",
        "report the installed Copilot SDK version",
    ),
    (
        "ui_setup_steps",
        _setup_steps,
        "fac1e86b4d51f7f1",
        "offer the Copilot CLI install from a server on another platform than the host",
    ),
):
    register(Patch(_INSTALL, _attr, _factory, _fingerprint, _why))

register(
    Patch(
        _INSTALL,
        "try_install_harness_cli",
        _try_install,
        "063f84189605e048",
        "install the Copilot SDK extra and its runtime instead of a binary",
        layer=1,
    )
)
register(
    Patch(
        "omnigent.onboarding.harness_readiness",
        "configured_harness_map",
        _configured_map,
        "f594ecb92a435406",
        "report the built-in Copilot CLI agent, and a Copilot SDK without its runtime",
        layer=1,
    )
)
register(
    Patch(
        "omnigent.onboarding.harness_readiness",
        "harness_is_configured",
        _harness_is_configured,
        "979d741ab8bc4909",
        "let the built-in Copilot CLI agent launch on a host without a config block",
        layer=1,
    )
)

for _module_name, _attr, _factory, _fingerprint, _why in (
    (
        "omnigent.onboarding.acp_auth",
        "resolve_acp_agent",
        _resolve_acp_agent,
        "0fd61fc3122b3854",
        "start the Copilot CLI without a config block; an entry in the config wins",
    ),
    (
        "omnigent.onboarding.acp_auth",
        "acp_file_mentions_map",
        _file_mentions,
        "4574e5b1d924e872",
        "report file mentions for the built-in Copilot CLI agent",
    ),
    (
        "omnigent.onboarding.copilot_auth",
        "copilot_sdk_installed",
        _sdk_installed,
        "b5985598231e108d",
        "count only SDK 2 without a leftover SDK 1.x as installed",
    ),
    (
        "omnigent.onboarding.copilot_auth",
        "install_copilot_sdk",
        _install_sdk,
        "5e80933e15b4e33c",
        "download the SDK 2 runtime with the install",
    ),
    (
        "omnigent.cli_config",
        "_prompt_install_copilot",
        _install_prompt,
        "6a15db91b4436a38",
        "name the uninstall of a leftover SDK 1.x instead of offering an install",
    ),
):
    register(Patch(_module_name, _attr, _factory, _fingerprint, _why))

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
        "give the native Copilot card the version its terminal runs, and why it cannot",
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
