"""Make the Copilot SDK and Copilot CLI installable from the web install path.

The install route, host frame and web dialogs already serve ``harness_install``
for npm and key-auth CLIs. These wrappers add the two Copilot harnesses to the
allowlist, install specs, readiness and probes; their behaviour lives in
``omnigent/onboarding/fork_copilot_install.py``. The try-install branch is in
``omnigent/onboarding/fork_harness_cli.py`` (see ``windows_harness_cli.py``).
"""

from __future__ import annotations

from typing import Any

from omnigent._fork.patches import Patch, register

_INSTALL = "omnigent.onboarding.harness_install"


def _leaf() -> Any:
    from omnigent.onboarding import fork_copilot_install

    return fork_copilot_install


def _installable_harnesses(original: Any, _module: Any) -> Any:
    def ui_installable_harnesses() -> frozenset[str]:
        return original() | _leaf().fork_installable_harnesses()

    return ui_installable_harnesses


def _install_key(original: Any, _module: Any) -> Any:
    def ui_install_key(harness: str) -> str | None:
        return original(harness) or _leaf().fork_install_key(harness)

    return ui_install_key


def _all_install_specs(original: Any, _module: Any) -> Any:
    def _all_harness_install() -> dict[str, Any]:
        return {**original(), **_leaf().fork_install_specs()}

    return _all_harness_install


def _all_name_to_key(original: Any, _module: Any) -> Any:
    def _all_harness_name_to_key() -> dict[str, str]:
        return {**original(), **_leaf().fork_name_to_key()}

    return _all_harness_name_to_key


def _configured_map(original: Any, _module: Any) -> Any:
    def configured_harness_map() -> dict[str, Any]:
        return _leaf().fork_readiness(original())

    return configured_harness_map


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


for _attr, _factory, _fingerprint, _why in (
    (
        "ui_installable_harnesses",
        _installable_harnesses,
        "0eaaf5248341d891",
        "allow the web to install the Copilot SDK (and the Copilot CLI on Windows)",
    ),
    (
        "ui_install_key",
        _install_key,
        "2522d91cf4ce7406",
        "resolve the Copilot harness ids to their install keys",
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
        "gate the Copilot CLI readiness on its binary on PATH",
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
):
    register(Patch(_INSTALL, _attr, _factory, _fingerprint, _why))

register(
    Patch(
        "omnigent.onboarding.harness_readiness",
        "configured_harness_map",
        _configured_map,
        "8ff93b5de176ea09",
        "report the Copilot CLI as binary-missing when its binary is not on PATH",
    )
)
