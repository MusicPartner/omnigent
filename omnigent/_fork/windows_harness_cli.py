"""Harness CLI install, discovery and probe hygiene on Windows."""

from __future__ import annotations

from typing import Any

from omnigent._fork.patches import Patch, register

_PLATFORM = "omnigent._platform"
_INSTALL = "omnigent.onboarding.harness_install"


def _install_command(original: Any, module: Any) -> Any:
    from omnigent.onboarding import fork_harness_cli

    return fork_harness_cli.wrap_harness_install_command(original, module)


def _try_install(original: Any, module: Any) -> Any:
    from omnigent.onboarding import fork_harness_cli

    return fork_harness_cli.wrap_try_install_harness_cli(original, module)


def _run_installer(original: Any, module: Any) -> Any:  # noqa: ARG001
    from omnigent.onboarding import fork_harness_cli

    return fork_harness_cli.wrap_run_installer(original)


def _fallback_dirs(original: Any, module: Any) -> Any:
    from omnigent.onboarding import fork_harness_cli

    return fork_harness_cli.wrap_cli_fallback_dirs(original, module)


def _run_isolated(original: Any, module: Any) -> Any:
    from omnigent.onboarding import fork_harness_cli

    return fork_harness_cli.wrap_run_isolated(original, module)


def _setup_hint(original: Any, module: Any) -> Any:  # noqa: ARG001
    from omnigent.native import windows_harness_gate

    return windows_harness_gate.wrap_harness_setup_hint(original)


def _launch_arguments(original: Any, module: Any) -> Any:  # noqa: ARG001
    from omnigent.native import windows_harness_gate

    return windows_harness_gate.wrap_normalize_extra_args(original)


def _terminal_hook(original: Any, module: Any) -> Any:  # noqa: ARG001
    from omnigent.native import windows_harness_gate

    return windows_harness_gate.wrap_resolve_hook(original)


for _module, _attr, _factory, _fingerprint, _why in (
    (
        _INSTALL,
        "harness_setup_hint",
        _setup_hint,
        "6196f7ce55ffbb31",
        "say why Windows cannot run a native harness instead of suggesting an install",
    ),
    (
        "omnigent.native.native_terminal",
        "normalize_extra_args",
        _launch_arguments,
        "8e9e124636ab3829",
        "refuse a launch command Windows cannot run before it creates a session",
    ),
    (
        "omnigent.native.native_dispatch",
        "resolve_hook",
        _terminal_hook,
        "93d069a13b8d6ac9",
        "refuse a native terminal Windows cannot run, on a launch and on a reattach",
    ),
    (
        _INSTALL,
        "harness_install_command",
        _install_command,
        "426dbf8a0373eccd",
        "install with the vendor PowerShell installer on Windows",
    ),
    (
        _INSTALL,
        "try_install_harness_cli",
        _try_install,
        "063f84189605e048",
        "skip the installer for a CLI that already works on Windows (not on an update)",
    ),
    (
        _INSTALL,
        "_run_installer",
        _run_installer,
        "5eae8f85f04bd718",
        "say why the installer of an update failed while the old CLI still works",
    ),
    (
        _PLATFORM,
        "_cli_fallback_dirs",
        _fallback_dirs,
        "31689aed107ad754",
        "probe the Windows install folders of vendor installers and npm",
    ),
    (
        _INSTALL,
        "run_isolated",
        _run_isolated,
        "dff18932b97cbbf1",
        "probe timeout override, offline version managers, Windows not-recognized as missing",
    ),
):
    register(Patch(_module, _attr, _factory, _fingerprint, _why))
