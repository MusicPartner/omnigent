"""Windows command rendering for self-upgrade, the resume hint and setup command text."""

# ruff: noqa: ARG001

from __future__ import annotations

from typing import Any

from omnigent._fork.patches import Patch, register

_UPDATE = "omnigent.update_check"
_RESUME = "omnigent.native._native_resume_hint"


def _is_windows(original: Any, module: Any) -> bool:
    from omnigent._platform import IS_WINDOWS

    return IS_WINDOWS


def _pip_invocation(original: Any, module: Any) -> Any:
    from omnigent import windows_update

    return windows_update.wrap_pip_invocation(vars(module), original)


def _run_upgrade(original: Any, module: Any) -> Any:
    from omnigent import windows_update

    return windows_update.wrap_run_upgrade(vars(module), original)


def _requote_shell_text(original: Any, module: Any) -> Any:
    from omnigent.native import windows_command_text

    return windows_command_text.requote_shell_text(original)


def _format_resume(original: Any, module: Any) -> Any:
    from omnigent.native import windows_resume_hint

    return windows_resume_hint.wrap_format_command(vars(module), original)


register(
    Patch(
        _UPDATE,
        "IS_WINDOWS",
        _is_windows,
        None,
        "expose the host platform flag the Windows wrappers read",
        create=True,
    )
)
register(
    Patch(_UPDATE, "_pip_invocation", _pip_invocation, "a0b0a4a18b5f7069", "quote pip for Windows")
)
register(
    Patch(
        _UPDATE,
        "_run_upgrade_command",
        _run_upgrade,
        "04a93b71035a0134",
        "split upgrade commands for Windows",
    )
)
register(
    Patch(
        _RESUME,
        "format_native_resume_command",
        _format_resume,
        "7d617356f80b008e",
        "render the resume command for PowerShell",
    )
)
for _module, _attr, _fingerprint in (
    ("omnigent.acp_cli_harnesses", "AcpCliHarness.login_command", "0870e4541730e283"),
    ("omnigent.onboarding.openclaw_config", "OpenClawAgentEntry.command_line", "8711c50dd407bcda"),
):
    register(
        Patch(
            _module,
            _attr,
            _requote_shell_text,
            _fingerprint,
            "quote setup command text for the Windows shell",
        )
    )
