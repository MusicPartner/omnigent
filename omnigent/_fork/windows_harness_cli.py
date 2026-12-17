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


def _fallback_dirs(original: Any, module: Any) -> Any:
    from omnigent.onboarding import fork_harness_cli

    return fork_harness_cli.wrap_cli_fallback_dirs(original, module)


def _resolve_cli(original: Any, module: Any) -> Any:
    from omnigent.onboarding import fork_harness_cli

    return fork_harness_cli.wrap_resolve_cli_binary(original, module)


def _run_isolated(original: Any, module: Any) -> Any:
    from omnigent.onboarding import fork_harness_cli

    return fork_harness_cli.wrap_run_isolated(original, module)


for _module, _attr, _factory, _fingerprint, _why in (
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
        "db9d3a082acf995f",
        "skip the installer for a CLI that already works on Windows (not on an update)",
    ),
    (
        _PLATFORM,
        "_cli_fallback_dirs",
        _fallback_dirs,
        "9bf1f46a9ec67663",
        "probe the Windows install folders of vendor installers and npm",
    ),
    (
        _PLATFORM,
        "resolve_cli_binary",
        _resolve_cli,
        "335b84889416a431",
        "resolve fallback-folder hits to the runnable .exe or .cmd on Windows",
    ),
    (
        _INSTALL,
        "run_isolated",
        _run_isolated,
        "4f4768b02b883c7c",
        "probe timeout override, offline version managers, Windows not-recognized as missing",
    ),
):
    register(Patch(_module, _attr, _factory, _fingerprint, _why))
