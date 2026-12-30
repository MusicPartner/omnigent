"""Harness CLI install, discovery and probe hygiene on Windows."""

from __future__ import annotations

import functools
from typing import Any

from omnigent._fork.patches import Patch, register
from omnigent.runtime.launch_contributions import (
    LaunchContributor,
    LaunchRequest,
    LaunchStage,
    register_launch_contributor,
)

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


def _missing_cli(original: Any, module: Any) -> Any:
    from omnigent.native import windows_harness_gate

    return windows_harness_gate.wrap_missing_harness_cli(original, module)


def _configured_map(original: Any, module: Any) -> Any:  # noqa: ARG001
    from omnigent.native import windows_harness_gate

    return windows_harness_gate.wrap_configured_map(original)


def _refuse_worker(request: LaunchRequest) -> None:
    from omnigent.harness_aliases import NATIVE_HARNESSES
    from omnigent.native import windows_harness_gate

    # A native harness gives the reason where its terminal starts.
    if request.harness not in NATIVE_HARNESSES:
        windows_harness_gate.ensure_harness_available(request.harness)


def _launch_arguments(original: Any, module: Any) -> Any:  # noqa: ARG001
    from omnigent.native import windows_harness_gate

    return windows_harness_gate.wrap_normalize_extra_args(original)


def _terminal_hook(original: Any, module: Any) -> Any:  # noqa: ARG001
    from omnigent.native import windows_harness_gate

    return windows_harness_gate.wrap_resolve_hook(original)


def _pi_version_floor(original: Any, module: Any) -> Any:  # noqa: ARG001
    from omnigent.native import windows_harness_gate

    return windows_harness_gate.wrap_pi_version_floor(original)


def _opencode_clear(original: Any, module: Any) -> Any:  # noqa: ARG001
    from omnigent.native import windows_harness_gate

    return windows_harness_gate.wrap_opencode_terminal(original)


for _module, _attr, _factory, _fingerprint, _why in (
    (
        "omnigent.harnesses.pi_native.main",
        "check_pi_cli_version_floor",
        _pi_version_floor,
        "3ab5dd86cc3cb76a",
        "give the refusal, not an upgrade, on a Windows host with an old Pi",
    ),
    (
        "omnigent.runner.native_controls",
        "_auto_create_opencode_terminal",
        _opencode_clear,
        "0f56d3b42151d569",
        "refuse /clear in an OpenCode terminal that Windows cannot run",
    ),
    (
        _INSTALL,
        "harness_setup_hint",
        _setup_hint,
        "6196f7ce55ffbb31",
        "say why Windows cannot run a harness instead of suggesting an install",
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

# Outermost, above acp_readiness (0) and claude_skill_shell (1): a refused harness is never probed.
register(
    Patch(
        _INSTALL,
        "missing_harness_cli",
        _missing_cli,
        "4d407fade7066381",
        "refuse a sub-agent, and a launch with an inference binding, that Windows cannot run",
        layer=2,
    )
)

register(
    Patch(
        "omnigent.onboarding.harness_readiness",
        "configured_harness_map",
        _configured_map,
        "f65ba8eda3db5e8b",
        "mark the harnesses that Windows cannot run, so every screen says why",
        # Above acp_readiness (0) and copilot_harness_install (1).
        layer=3,
    )
)


def _create_check(original: Any, module: Any) -> Any:  # noqa: ARG001
    from omnigent.native import windows_harness_gate

    return windows_harness_gate.wrap_create_check(original)


# Above acp_readiness (0), which gives the check the session's own ACP agent.
register(
    Patch(
        "omnigent.server.routes._session_harness_readiness",
        "validate_create_harness_readiness",
        _create_check,
        "51f6393fb4598a2b",
        "add why Windows cannot run a harness to the create that its host refuses",
        layer=1,
    )
)


def _setup_step(original: Any, module: Any, *, harness: str) -> Any:  # noqa: ARG001
    from omnigent.native import windows_harness_gate

    return windows_harness_gate.wrap_setup_step(original, harness)


for _attr, _harness, _fingerprint in (
    ("_manage_opencode_harness", "opencode", "c7243738d41e9bb4"),
    ("_manage_qwen_harness", "qwen", "81da44285f47b478"),
    ("_manage_harness_providers", "pi", "73949834e5c6e10b"),
    ("_manage_cursor_native_harness", "cursor-native", "e486fc491e8faf72"),
    ("_manage_goose_harness", "goose", "367292aaff51e7db"),
    ("_manage_kimi_harness", "kimi", "c092dbdba9930dbb"),
    ("_manage_devin_harness", "devin-native", "e5cefb945f47ad28"),
    ("_manage_kiro_harness", "kiro-native", "0072d41eef57328d"),
):
    _why = "say why Windows cannot run a harness instead of offering its install"
    _step = functools.partial(_setup_step, harness=_harness)
    register(Patch("omnigent.cli_config", _attr, _step, _fingerprint, _why))

# Without a terminal, the worker's start is the one step every launch passes.
register_launch_contributor(
    LaunchContributor(
        "windows-refused-harness", 0, frozenset({LaunchStage.WORKER_START}), _refuse_worker
    )
)
