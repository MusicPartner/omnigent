"""Retry native-harness state replaces that another process briefly holds open on Windows."""

# ruff: noqa: ARG001

from __future__ import annotations

from typing import Any

from omnigent._fork.patches import Patch, register


def _retry_replace(original: Any, module: Any) -> Any:
    from omnigent import windows_file_locks

    return windows_file_locks.wrap_retry_on_sharing_violation(original)


# Only writers that let PermissionError propagate: a helper that swallows OSError
# itself would never reach the retry.
_ATOMIC_WRITERS = (
    ("omnigent.harnesses.claude_native.forwarder", "_write_json_atomic"),
    ("omnigent.harnesses.claude_native.state", "write_launch_state"),
    ("omnigent.harnesses.claude_native.state", "redirect_launch_state"),
    ("omnigent.harnesses.claude_native.status", "_write_record_atomic"),
    ("omnigent.harnesses.codex_native.state", "write_launch_state"),
    ("omnigent.harnesses.opencode_native.state", "write_launch_state"),
    ("omnigent.harnesses.cursor_native.status", "write_posted_count"),
    ("omnigent.harnesses.hermes_native.status", "write_posted_count"),
    ("omnigent.harnesses.kiro_native.session_forwarder", "_write_state"),
    ("omnigent.native.policy_allow_cache", "_write_state"),
    ("omnigent.native._native_post_delivery", "_rewrite_dead_letter_entries"),
    ("omnigent.config", "save_global_config"),
)
_FINGERPRINTS = {
    ("omnigent.config", "save_global_config"): "66d6880f8d7173d9",
    ("omnigent.harnesses.claude_native.forwarder", "_write_json_atomic"): "277a2af9be18ccd5",
    ("omnigent.harnesses.claude_native.state", "write_launch_state"): "5770e9dfeff2d156",
    ("omnigent.harnesses.claude_native.state", "redirect_launch_state"): "54d56f15cb702407",
    ("omnigent.harnesses.claude_native.status", "_write_record_atomic"): "63aa4e4fb0bf8ee1",
    ("omnigent.harnesses.codex_native.state", "write_launch_state"): "0e04e1a7ed817e6f",
    ("omnigent.harnesses.opencode_native.state", "write_launch_state"): "662a6efd097840a8",
    ("omnigent.harnesses.cursor_native.status", "write_posted_count"): "b92761924ec5ff5e",
    ("omnigent.harnesses.hermes_native.status", "write_posted_count"): "26e6cfefcfcd9c83",
    ("omnigent.harnesses.kiro_native.session_forwarder", "_write_state"): "494962329a668201",
    ("omnigent.native.policy_allow_cache", "_write_state"): "c0503d1216077084",
    (
        "omnigent.native._native_post_delivery",
        "_rewrite_dead_letter_entries",
    ): "b615396dd015838c",
}

for _module, _attr in _ATOMIC_WRITERS:
    register(
        Patch(
            _module,
            _attr,
            _retry_replace,
            _FINGERPRINTS[(_module, _attr)],
            "retry the atomic state replace while another process holds the file open",
        )
    )
