"""Retry file replaces and reads that another process or thread blocks on Windows."""

# ruff: noqa: ARG001

from __future__ import annotations

from typing import Any

from omnigent._fork.patches import Patch, register


def _retry_replace(original: Any, module: Any) -> Any:
    from omnigent import windows_file_locks

    return windows_file_locks.wrap_retry_on_sharing_violation(original)


# Only functions that let PermissionError propagate: a helper that swallows OSError
# itself would never reach the retry.
_ATOMIC_WRITERS = (
    ("omnigent.harnesses.claude_native.bridge", "_read_json_file"),
    ("omnigent.harnesses.claude_native.bridge", "_write_private_file"),
    ("omnigent.harnesses.claude_native.forwarder", "_write_json_atomic"),
    ("omnigent.harnesses.claude_native.state", "write_launch_state"),
    ("omnigent.harnesses.claude_native.state", "redirect_launch_state"),
    ("omnigent.harnesses.claude_native.status", "_write_record_atomic"),
    ("omnigent.harnesses.codex_native.state", "write_launch_state"),
    ("omnigent.harnesses.copilot_native.bridge", "write_tmux_target"),
    ("omnigent.native.policy_allow_cache", "_write_state"),
    ("omnigent.native._native_post_delivery", "_rewrite_dead_letter_entries"),
    ("omnigent.config", "save_global_config"),
    ("omnigent.stores.artifact_store.local", "LocalArtifactStore.put"),
    ("omnigent.stores.artifact_store.local", "LocalArtifactStore.get"),
)
_FINGERPRINTS = {
    ("omnigent.config", "save_global_config"): "66d6880f8d7173d9",
    ("omnigent.harnesses.claude_native.bridge", "_read_json_file"): "2202aab64a4d0f50",
    ("omnigent.harnesses.claude_native.bridge", "_write_private_file"): "99eb418693ba05ff",
    ("omnigent.harnesses.claude_native.forwarder", "_write_json_atomic"): "277a2af9be18ccd5",
    ("omnigent.harnesses.claude_native.state", "write_launch_state"): "5770e9dfeff2d156",
    ("omnigent.harnesses.claude_native.state", "redirect_launch_state"): "54d56f15cb702407",
    ("omnigent.harnesses.claude_native.status", "_write_record_atomic"): "63aa4e4fb0bf8ee1",
    ("omnigent.harnesses.codex_native.state", "write_launch_state"): "0e04e1a7ed817e6f",
    ("omnigent.harnesses.copilot_native.bridge", "write_tmux_target"): "a29af074e0e56f26",
    ("omnigent.native.policy_allow_cache", "_write_state"): "c0503d1216077084",
    (
        "omnigent.native._native_post_delivery",
        "_rewrite_dead_letter_entries",
    ): "b615396dd015838c",
    ("omnigent.stores.artifact_store.local", "LocalArtifactStore.put"): "ebf3ce7b2a3928df",
    ("omnigent.stores.artifact_store.local", "LocalArtifactStore.get"): "95219891c9ceddd0",
}

for _module, _attr in _ATOMIC_WRITERS:
    register(
        Patch(
            _module,
            _attr,
            _retry_replace,
            _FINGERPRINTS[(_module, _attr)],
            "retry the file replace or read while another process holds the file open",
        )
    )
