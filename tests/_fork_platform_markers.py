"""Fork-owned platform markers applied by node id, keeping upstream test files untouched.

Each entry marks a whole file (no ``::``) or one test (``file::[Class::]name``).
"""

from __future__ import annotations

from typing import NamedTuple

import pytest


class MarkerEntry(NamedTuple):
    target: str
    marker: str
    reason: str


_RELAY_SH = "executes the POSIX /bin/sh relay command"
_HOOK_SH = "executes the POSIX /bin/sh hook guard"

MARKER_ENTRIES: tuple[MarkerEntry, ...] = (
    MarkerEntry("tests/inner/egress/test_relay.py", "posix_only", "POSIX-only relay behavior"),
    MarkerEntry("tests/inner/test_bwrap_sandbox.py", "posix_only", "bwrap is Linux-only"),
    MarkerEntry("tests/inner/test_seatbelt_sandbox.py", "posix_only", "seatbelt is macOS-only"),
    MarkerEntry(
        "tests/inner/egress/test_proxy.py::test_proxy_start_unix",
        "posix_only",
        "needs unix domain sockets",
    ),
    MarkerEntry(
        "tests/inner/test_codex_staging.py::test_staging_root_tightens_a_loose_preexisting_mode",
        "posix_only",
        "needs POSIX file modes",
    ),
    MarkerEntry(
        "tests/inner/test_cursor_executor.py::test_ensure_session_writes_hooks_json",
        "posix_only",
        "needs POSIX hook scripts",
    ),
    MarkerEntry(
        "tests/inner/test_cursor_native_executor.py::TestBridge::test_tmux_target_round_trip",
        "posix_only",
        "needs a POSIX tmux socket path",
    ),
    MarkerEntry(
        "tests/inner/test_kimi_native_executor.py::TestBridge::test_tmux_target_round_trip",
        "posix_only",
        "needs a POSIX tmux socket path",
    ),
    MarkerEntry(
        "tests/inner/test_hermes_executor.py::TestSetupHermesHome::test_home_is_owner_only",
        "posix_only",
        "needs POSIX file modes",
    ),
    MarkerEntry(
        "tests/inner/test_terminal_orphan_ownership.py"
        "::test_sweep_only_kills_real_tmux_with_proven_dead_owner",
        "posix_only",
        "needs a real tmux",
    ),
    MarkerEntry(
        "tests/inner/test_terminal_probe_diagnostics.py"
        "::test_unavailable_error_retains_both_probes_before_cleanup",
        "posix_only",
        "needs POSIX tmux probing",
    ),
    MarkerEntry(
        "tests/native/test_tool_observer_hook.py"
        "::test_posts_the_event_to_the_relay_without_exposing_the_token",
        "posix_only",
        _RELAY_SH,
    ),
    MarkerEntry(
        "tests/native/test_tool_observer_hook.py"
        "::test_posts_the_event_directly_when_all_proxy_is_set",
        "posix_only",
        _RELAY_SH,
    ),
    MarkerEntry(
        "tests/native/test_tool_observer_hook.py"
        "::test_posts_a_large_event_without_waiting_for_100_continue",
        "posix_only",
        _RELAY_SH,
    ),
    MarkerEntry(
        "tests/native/test_tool_observer_hook.py"
        "::test_runs_the_hook_module_until_the_relay_writes_its_env_file",
        "posix_only",
        _RELAY_SH,
    ),
    MarkerEntry(
        "tests/native/test_tool_observer_hook.py::test_runs_the_hook_module_on_a_host_without_curl",
        "posix_only",
        _RELAY_SH,
    ),
    MarkerEntry(
        "tests/native/test_tool_observer_hook.py"
        "::test_reports_a_missing_relay_on_stderr_and_still_exits_0",
        "posix_only",
        _RELAY_SH,
    ),
    MarkerEntry(
        "tests/native/test_policy_allow_cache.py"
        "::test_failed_invalidation_cannot_be_undone_by_a_stale_answer",
        "posix_only",
        _HOOK_SH,
    ),
    MarkerEntry(
        "tests/native/test_policy_allow_cache.py"
        "::test_invalidation_that_times_out_holds_against_the_writer_holding_the_lock",
        "posix_only",
        _HOOK_SH,
    ),
    MarkerEntry(
        "tests/native/test_policy_allow_cache.py"
        "::test_guarded_hook_command_answers_only_open_windows_and_valid_events",
        "posix_only",
        _HOOK_SH,
    ),
)


def _matches(nodeid: str, target: str) -> bool:
    if "::" not in target:
        return nodeid.startswith(target + "::")
    # Parametrize ids are appended as ``[...]``; match the bare test name.
    return nodeid.split("[", 1)[0] == target


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    for item in items:
        for entry in MARKER_ENTRIES:
            if _matches(item.nodeid, entry.target):
                item.add_marker(getattr(pytest.mark, entry.marker)(reason=entry.reason))
