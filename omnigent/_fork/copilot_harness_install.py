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
It shares the key of the Copilot CLI agent, and reports a missing or too old program like
every other terminal.
"""

from __future__ import annotations

import dataclasses
import functools
from typing import Any

from omnigent._fork.harness_version_sources import INSTALLER_LOOKUPS
from omnigent._fork.patches import Patch, register
from omnigent.harness_availability import HARNESS_CLI_UNRESPONSIVE
from omnigent.onboarding.copilot_sdk_distribution import COPILOT_SDK_DISTRIBUTION

_INSTALL = "omnigent.onboarding.harness_install"


def _leaf() -> Any:
    from omnigent.onboarding import fork_copilot_install

    return fork_copilot_install


INSTALLER_LOOKUPS[COPILOT_SDK_DISTRIBUTION] = lambda timeout_s: _leaf().newest_copilot_sdk_version(
    timeout_s
)


def _native_harnesses() -> frozenset[str]:
    return _leaf().COPILOT_NATIVE_HARNESSES


def _installable_harnesses(original: Any, _module: Any) -> Any:
    def ui_installable_harnesses() -> frozenset[str]:
        return original() | _leaf().fork_installable_harnesses() | _native_harnesses()

    return ui_installable_harnesses


def _install_key(original: Any, _module: Any) -> Any:
    def ui_install_key(harness: str) -> str | None:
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


def _try_install(original: Any, module: Any) -> Any:
    def try_install_harness_cli(key: str, *, update: bool = False) -> Any:
        from omnigent.onboarding.fork_harness_state import (
            key_state,
            named_command,
            update_step,
        )

        if key == _leaf().COPILOT_SDK_KEY:
            return _leaf().install_copilot_sdk_for_host(update=update)
        if key == _leaf().COPILOT_CLI_KEY and (program := module.harness_cli_binary(key)):
            if update or not module.harness_cli_installed(key):
                return _leaf().update_copilot_cli(program)
        elif (named := named_command(key)) and (update or not module.harness_cli_installed(key)):
            # The installer would change another program than the one that is started.
            reason = key_state(key)[1] or f"{update_step(key, named)}."
            return module.HarnessInstallResult(False, reason)
        return original(key, update=update)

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
        steps = list(original(harness))
        if module.ui_install_key(harness) in _leaf().fork_installable_harnesses():
            steps.append(
                module.SetupStep(
                    kind="auth",
                    title="Sign in to GitHub Copilot",
                    detail="Sign in with your GitHub account on the host.",
                    action="command",
                    command="copilot login",
                    status_key="authed",
                )
            )
        return steps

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
        return {_leaf().COPILOT_CLI_KEY: True, **original(config)}

    return acp_file_mentions_map


def _availability(original: Any, module: Any) -> Any:
    @functools.wraps(original)
    def _harness_availability_core(harness: str) -> Any:
        canonical = module._canonical_harness(harness)
        # Without psmux upstream's own answer stands, whether the CLI is there or not.
        if canonical != _leaf().COPILOT_NATIVE_HARNESS or (
            not module.native_harness_terminal_supported(canonical)
        ):
            return original(harness)
        if configured := _leaf().configured_terminal_state():
            return configured[0]
        return module._binary_availability_reason(_leaf().COPILOT_CLI_KEY)

    return _harness_availability_core


def _terminal_missing(original: Any, _module: Any) -> Any:
    """The host's check before a start looks for the program that the terminal starts."""

    @functools.wraps(original)
    def missing_harness_cli(harness: str, timeout: float | None = None) -> Any:
        spec = original(harness, timeout)
        own = _leaf().copilot_cli_install_spec()
        # A missing psmux comes first.
        if harness not in _native_harnesses() or (spec and spec.binary != own.binary):
            return spec
        configured = _leaf().configured_terminal_state()
        if configured is None:
            return spec
        state, sentence = configured
        if state in (True, HARNESS_CLI_UNRESPONSIVE):
            return None
        hint = (sentence or "").removesuffix(".")
        return dataclasses.replace(own, package=None, install_command=None, install_hint=hint)

    return missing_harness_cli


def _terminal_hint(original: Any, _module: Any) -> Any:
    @functools.wraps(original)
    def harness_setup_hint(harness: str | None) -> str:
        from omnigent.onboarding.harness_readiness import native_harness_terminal_supported

        if (
            harness is not None
            and harness in _native_harnesses()
            and native_harness_terminal_supported(harness)
        ):
            _state, sentence = _leaf().configured_terminal_state() or (True, None)
            if sentence:
                return sentence.removesuffix(".")
        return original(harness)

    return harness_setup_hint


def _show_harness(original: Any, _module: Any) -> Any:
    @functools.wraps(original)
    def _show_acp_cli_harness(name: str) -> None:
        from omnigent.onboarding.copilot_cli_login import show_copilot_program

        terminal = name == _leaf().COPILOT_NATIVE_HARNESS
        if terminal or name == _leaf().COPILOT_CLI_KEY:
            show_copilot_program(terminal)
        else:
            original(name)

    return _show_acp_cli_harness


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


def _program_offer(original: Any, _module: Any) -> Any:
    @functools.wraps(original)
    def _manage_copilot_harness() -> None:
        from omnigent.onboarding import copilot_auth
        from omnigent.onboarding.fork_copilot_names import COPILOT_SDK_NAME
        from omnigent.onboarding.interactive import console, select

        leaf = _leaf()
        # With the SDK there but not its program, upstream offers no install.
        if copilot_auth.copilot_sdk_installed() and not leaf.copilot_sdk_is_installed():
            title = f"{COPILOT_SDK_NAME} has not downloaded its program. Download it now?"
            choice = select(title, ["Download it now", "Not now"], clear_on_exit=True)
            if choice < 0:
                return
            if choice == 0:
                reason = leaf.install_copilot_sdk_for_host().reason
                console.print(f"  {reason or '✓ The program is downloaded.'}")
        original()

    return _manage_copilot_harness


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
        "add the sign-in of GitHub Copilot to its setup steps",
    ),
):
    register(Patch(_INSTALL, _attr, _factory, _fingerprint, _why))

register(
    Patch(
        _INSTALL,
        "try_install_harness_cli",
        _try_install,
        "063f84189605e048",
        "install the Copilot SDK extra and its runtime, and let an installed CLI update itself",
        layer=1,
    )
)
register(
    Patch(
        "omnigent.onboarding.harness_readiness",
        "configured_harness_map",
        _configured_map,
        "f65ba8eda3db5e8b",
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
    (
        "omnigent.cli_config",
        "_manage_copilot_harness",
        _program_offer,
        "c08d5c5770dea82f",
        "offer the download of the SDK's program when only that is missing",
    ),
):
    register(Patch(_module_name, _attr, _factory, _fingerprint, _why))

register(
    Patch(
        "omnigent.onboarding.harness_readiness",
        "_harness_availability_core",
        _availability,
        "0b346e0451b4fb54",
        "report native Copilot as binary-missing or version-too-low when it cannot start",
    )
)
for _attr, _factory, _fingerprint, _why in (
    (
        "missing_harness_cli",
        _terminal_missing,
        "4d407fade7066381",
        "let the Copilot terminal start the program that only its config names",
    ),
    (
        "harness_setup_hint",
        _terminal_hint,
        "6196f7ce55ffbb31",
        "say what is wrong with the program that the Copilot terminal's config names",
    ),
):
    # Above the checks and hints for every harness.
    register(Patch(_INSTALL, _attr, _factory, _fingerprint, _why, layer=3))
register(
    Patch(
        "omnigent.cli_config",
        "_show_acp_cli_harness",
        _show_harness,
        "0ec9f5746a129ea8",
        "show the state of GitHub Copilot's own terminal in omni setup",
    )
)
