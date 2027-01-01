"""Fork-owned platform markers applied by node id, keeping upstream test files untouched.

Each entry marks a whole file (no ``::``), one test (``file::[Class::]name``), one
parametrized case (``file::name[id]``) or every test in a class (``file::Class``).
"""

from __future__ import annotations

import asyncio
import contextlib
import errno
import functools
import importlib
import importlib.abc
import inspect
import itertools
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import types
from collections.abc import Callable, Generator, Iterator
from pathlib import Path, PurePosixPath
from typing import Any, NamedTuple

import httpx
import pytest


class MarkerEntry(NamedTuple):
    target: str
    marker: str
    reason: str


_RELAY_SH = "executes the POSIX /bin/sh relay command"
_HOOK_SH = "executes the POSIX /bin/sh hook guard"

# v0.24 upstream features and assumptions that are POSIX-only on Windows.
_W082_MODEL_ACCESS = "Claude model access has no Windows design yet (W-082)"
_JOBOBJECT_POLICY = "upstream refuses Claude SDK filesystem/network policy with windows_jobobject"
_POSIX_LAUNCHER_RUNTIME = "validates the linux_bwrap/darwin_seatbelt launcher runtime"
_CONTAINED_SKILLS = "contained bundle skills need O_NOFOLLOW and directory-relative opens"
_PI_PLUGIN_COMMANDS = (
    "upstream writes no Claude plugin commands on Windows: ':' is not allowed in file names"
)
_WINDOWS_EXPANDUSER = "Windows expanduser reads USERPROFILE and never rejects ~user"
_WINDOWS_CODEX_STOP = (
    "Windows Codex stop tears the app server down instead of sending turn/interrupt "
    "(covered by tests/runner/test_native_interrupt_runner_fork.py)"
)
_LOOP_LEAVES_ROOT = (
    "refused with another message: Windows collapses loop/.. as text, so the path leaves the root"
)

MARKER_ENTRIES: tuple[MarkerEntry, ...] = (
    MarkerEntry(
        "tests/runner/test_app_sessions_native_events_lifecycle.py::"
        "test_events_stop_session_on_codex_native_uses_turn_interrupt_without_marker",
        "posix_only",
        _WINDOWS_CODEX_STOP,
    ),
    MarkerEntry(
        "tests/runner/test_app_sessions_native_events_lifecycle.py::"
        "test_events_stop_on_codex_native_cancels_mcp_startup_without_active_turn[stop_session]",
        "posix_only",
        _WINDOWS_CODEX_STOP,
    ),
    MarkerEntry(
        "tests/runner/test_native_interrupt_runner.py::test_codex_and_pi_stop_route_to_interrupt",
        "posix_only",
        _WINDOWS_CODEX_STOP,
    ),
    MarkerEntry(
        "tests/inner/test_databricks_executor.py::test_codex_executor_gateway_uses_host_only_oauth_profile",
        "posix_only",
        "asserts the POSIX databricks CLI auth command; Windows uses the Python token entry",
    ),
    MarkerEntry(
        "tests/e2e/test_pi_native_fork_parallel_tool_results_e2e.py",
        "posix_only",
        "needs a short /tmp AF_UNIX path; hangs on Windows",
    ),
    # tests/host/test_connect.py (W-151 triage)
    MarkerEntry(
        "tests/host/test_connect.py::test_handle_launch_recreates_missing_workspace",
        "posix_only",
        "asserts the recreated directory as a POSIX path in the log text",
    ),
    MarkerEntry(
        "tests/host/test_connect.py::test_handle_launch_prints_exact_runner_log_path",
        "posix_only",
        "asserts a forward-slash runner log path; Windows prints backslashes",
    ),
    MarkerEntry(
        "tests/host/test_connect.py::test_handle_launch_immediate_exit_reports_exit_code_and_log_tail",
        "posix_only",
        "asserts a forward-slash runner log path; Windows prints backslashes",
    ),
    MarkerEntry(
        "tests/host/test_connect.py::test_reap_orphans_reaps_orphaned_children",
        "posix_only",
        "uses os.fork",
    ),
    MarkerEntry(
        "tests/host/test_connect.py::test_handle_stat_expands_tilde",
        "posix_only",
        "sets only HOME; Windows expanduser reads USERPROFILE",
    ),
    MarkerEntry(
        "tests/host/test_connect.py::test_handle_list_dir_expands_tilde",
        "posix_only",
        "sets only HOME; Windows expanduser reads USERPROFILE",
    ),
    MarkerEntry(
        "tests/host/test_connect.py::test_handle_create_dir_expands_tilde",
        "posix_only",
        "sets only HOME; Windows expanduser reads USERPROFILE",
    ),
    MarkerEntry(
        "tests/host/test_connect.py::test_build_runner_env_allowlists_host_env_and_strips_secrets",
        "posix_only",
        "asserts POSIX /srv paths",
    ),
    MarkerEntry(
        "tests/host/test_connect.py::test_live_host_real_readiness_map_recovers_after_tmux_install",
        "posix_only",
        "needs a real tmux",
    ),
    MarkerEntry(
        "tests/e2e/test_native_policy_allow_cache_e2e.py",
        "posix_only",
        "runs the hook through /bin/sh; Windows hooks skip the POSIX allow-cache guard (W-074)",
    ),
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
        "tests/inner/test_terminal_start_dir_format.py"
        "::test_launch_directory_is_not_a_tmux_format",
        "posix_only",
        "drives the tmux launch; Windows panes launch through PsmuxTerminalInstance, which "
        "passes the folder as an argument that psmux does not expand",
    ),
    MarkerEntry(
        "tests/inner/test_os_env.py::test_file_readers_refuse_unresolved_components",
        "posix_only",
        "expects the symlink-loop message; Windows resolves the link and refuses the path "
        "as outside the workspace",
    ),
    MarkerEntry(
        "tests/host/test_local_server_listen_fd.py"
        "::ListenerTest::test_bind_loopback_listener_listens_before_returning",
        "posix_only",
        "Windows cannot hand a listening socket to a child, so nothing there uses this listener",
    ),
    MarkerEntry(
        "tests/host/test_local_server_listen_fd.py"
        "::ListenerTest::test_inherited_listener_without_so_acceptconn_listens",
        "posix_only",
        "Windows cannot hand a listening socket to a child, so nothing there uses this listener",
    ),
    MarkerEntry(
        "tests/host/test_local_server_reuse_owner.py::test_no_listener_is_not_ours",
        "posix_only",
        "compares POSIX user ids",
    ),
    MarkerEntry(
        "tests/host/test_local_server_reuse_owner.py"
        "::test_ensure_refuses_a_second_server_when_the_listener_is_unverifiable",
        "posix_only",
        "Windows has no listener owner to read: upstream keeps the health probe there",
    ),
    MarkerEntry(
        "tests/host/test_local_server_reuse_owner.py"
        "::test_an_unknown_owner_makes_the_daemon_url_foreign",
        "posix_only",
        "patches the /proc reader, which Windows does not use "
        "(tests/host/test_windows_local_server_listener.py)",
    ),
    *(
        MarkerEntry(
            f"tests/server/scheduled/test_session_triggers.py::{name}",
            "posix_only",
            "Windows' monotonic clock moves in 15.6 ms steps before Python 3.13: a list read in "
            "the tick of an invalidation is read once more",
        )
        for name in (
            "test_cached_triggers_are_validated_once_for_repeated_unrelated_events",
            "test_cached_trigger_candidates_refresh_after_an_edit",
        )
    ),
    *(
        MarkerEntry(f"tests/runtime/test_filesystem_registry.py::{name}", "posix_only", reason)
        for reason, names in {
            "creates a file name Windows does not allow": (
                "test_git_list_changed_files_reads_whole_tree_in_the_cached_untracked_mode",
                "test_git_list_changed_files_ignores_untracked_files_config",
                "test_git_list_changed_files_expands_new_dirs_in_subdir_workspace",
                "test_git_list_changed_files_lists_new_dirs_whose_names_are_not_utf8",
                "test_git_list_changed_files_renames_across_a_skip_dir_show_the_visible_side",
            ),
            "its fixture deletes a read-only Git object, which Windows refuses": (
                "test_list_tracked_files_disables_fetch",
                "test_change_reads_disable_fetch",
                "test_operator_switch_lets_reads_fetch_again",
                "test_the_transport_restriction_alone_stops_the_fetch",
            ),
        }.items()
        for name in names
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
    MarkerEntry(
        "tests/harnesses/codex_native/app_server/test_startup.py::test_readiness_failure_records_app_server_state_before_cleanup",
        "posix_only",
        "needs POSIX executable stubs",
    ),
    MarkerEntry(
        "tests/inner/egress/test_ca.py::test_ensure_ca_key_permissions",
        "posix_only",
        "needs POSIX file modes",
    ),
    MarkerEntry(
        "tests/inner/sandbox/test_tcp_egress.py::test_tcp_route_parsers_and_runtime_reject_weak_backend",
        "posix_only",
        "uses unix domain sockets",
    ),
    MarkerEntry(
        "tests/inner/sandbox/test_tcp_egress.py::test_tcp_broker_rejects_mixed_public_and_private_dns_without_dial",
        "posix_only",
        "uses unix domain sockets",
    ),
    MarkerEntry(
        "tests/inner/sandbox/test_tcp_egress.py::test_tcp_dial_with_high_descriptor",
        "posix_only",
        "needs POSIX file descriptor numbering",
    ),
    MarkerEntry(
        "tests/inner/sandbox/test_tcp_egress.py::test_tcp_relay_with_high_descriptor",
        "posix_only",
        "needs POSIX file descriptor numbering",
    ),
    MarkerEntry(
        "tests/inner/sandbox/test_tcp_egress.py::test_tcp_connector_round_trip_and_revocation",
        "posix_only",
        "uses unix domain sockets",
    ),
    MarkerEntry(
        "tests/inner/sandbox/test_tcp_egress.py::test_tcp_upstream_half_close_preserves_pending_input",
        "posix_only",
        "uses unix domain sockets",
    ),
    MarkerEntry(
        "tests/inner/sandbox/test_tcp_egress.py::test_tcp_connector_timeouts_release_stream",
        "posix_only",
        "uses unix domain sockets",
    ),
    MarkerEntry(
        "tests/inner/sandbox/test_tcp_egress.py::test_tcp_backpressure_releases_stream",
        "posix_only",
        "uses unix domain sockets",
    ),
    MarkerEntry(
        "tests/inner/sandbox/test_tcp_egress.py::test_tcp_broker_pins_dns_answer_before_dialing",
        "posix_only",
        "uses unix domain sockets",
    ),
    MarkerEntry(
        "tests/inner/sandbox/test_tcp_egress.py::test_tcp_quota_denial_reports_frame_and_accounting",
        "posix_only",
        "uses unix domain sockets",
    ),
    MarkerEntry(
        "tests/inner/sandbox/test_tcp_egress.py::test_tcp_broker_rejects_empty_input_frames",
        "posix_only",
        "uses unix domain sockets",
    ),
    MarkerEntry(
        "tests/inner/sandbox/test_tcp_egress.py::test_tcp_broker_rejects_non_ascii_capability",
        "posix_only",
        "uses unix domain sockets",
    ),
    MarkerEntry(
        "tests/inner/sandbox/test_tcp_egress.py::test_tcp_broker_busy_has_a_useful_error",
        "posix_only",
        "uses unix domain sockets",
    ),
    MarkerEntry(
        "tests/inner/sandbox/test_tcp_egress.py::test_tcp_broker_rejects_malformed_initial_requests",
        "posix_only",
        "uses unix domain sockets",
    ),
    MarkerEntry(
        "tests/inner/sandbox/test_tcp_egress.py::test_tcp_handshake_trickle_has_an_absolute_deadline",
        "posix_only",
        "uses unix domain sockets",
    ),
    MarkerEntry(
        "tests/inner/sandbox/test_tcp_egress.py::test_tcp_revocation_during_slow_quota_denial",
        "posix_only",
        "uses unix domain sockets",
    ),
    MarkerEntry(
        "tests/inner/sandbox/test_tcp_egress.py::test_tcp_broker_initialization_failure_removes_socket",
        "posix_only",
        "uses unix domain sockets",
    ),
    MarkerEntry(
        "tests/inner/sandbox/test_tcp_egress.py::test_tcp_revocation_prevents_dial_after_stalled_dns",
        "posix_only",
        "uses unix domain sockets",
    ),
    MarkerEntry(
        "tests/inner/sandbox/test_tcp_egress.py::test_tcp_terminal_cancelled_cleanup_still_revokes_broker",
        "posix_only",
        "uses unix domain sockets",
    ),
    MarkerEntry(
        "tests/inner/test_claude_router_hook.py::test_advertisement_from_a_dead_pid_is_rejected",
        "posix_only",
        "needs a POSIX pid liveness probe",
    ),
    MarkerEntry(
        "tests/inner/test_codex_executor.py::TestCodexExecutor::test_app_server_uses_isolated_codex_home_and_cleans_it_up",
        "posix_only",
        "needs POSIX file modes",
    ),
    MarkerEntry(
        "tests/inner/test_codex_executor.py::TestCodexAppServerSessionHomeStaging::test_start_stages_home_under_the_staging_root_not_cwd",
        "posix_only",
        "needs POSIX file modes",
    ),
    MarkerEntry(
        "tests/inner/test_codex_executor.py::TestCodexAppServerSessionHomeStaging::test_start_falls_back_to_tempdir_when_staging_root_uncreatable",
        "posix_only",
        "needs POSIX file modes",
    ),
    MarkerEntry(
        "tests/inner/test_credential_refresh.py::test_private_socket_renewal_and_failed_refresh",
        "posix_only",
        "needs POSIX sockets and file modes",
    ),
    MarkerEntry(
        "tests/inner/test_credential_refresh.py::test_readonly_broker_is_rejected_before_contact",
        "posix_only",
        "needs POSIX sockets and file modes",
    ),
    MarkerEntry(
        "tests/inner/test_credential_refresh.py::test_hardlinked_broker_is_rejected_before_contact",
        "posix_only",
        "needs POSIX sockets and file modes",
    ),
    MarkerEntry(
        "tests/inner/test_credential_refresh.py::test_socket_without_interval_remains_startup_only",
        "posix_only",
        "needs POSIX sockets and file modes",
    ),
    MarkerEntry(
        "tests/inner/test_credential_refresh.py::test_socket_deadline_bounds_dribbling_response",
        "posix_only",
        "needs POSIX sockets and file modes",
    ),
    MarkerEntry(
        "tests/inner/test_cwd_scan.py::test_wildcard_allows_created_dotpaths_but_still_masks_escape",
        "posix_only",
        "needs POSIX symlinks and permission bits",
    ),
    MarkerEntry(
        "tests/inner/test_cwd_scan.py::test_unreadable_subdirectory_is_skipped_silently",
        "posix_only",
        "needs POSIX symlinks and permission bits",
    ),
    MarkerEntry(
        "tests/inner/test_os_env.py::test_shell_command_is_not_rerun_when_its_helper_dies_before_replying",
        "posix_only",
        "needs POSIX signals and /bin/sh helpers",
    ),
    MarkerEntry(
        "tests/inner/test_os_env.py::test_read_is_answered_by_a_new_helper_when_the_first_dies_before_replying",
        "posix_only",
        "needs POSIX signals and /bin/sh helpers",
    ),
    MarkerEntry(
        "tests/inner/test_os_env.py::test_close_stops_the_helper_and_releases_its_spawner_thread",
        "posix_only",
        "needs POSIX signals and /bin/sh helpers",
    ),
    MarkerEntry(
        "tests/inner/test_terminal_clipboard.py::test_native_helper_submits_exact_text_without_host_clipboard_access",
        "posix_only",
        "uses unix domain sockets",
    ),
    MarkerEntry(
        "tests/inner/test_terminal_clipboard.py::test_helper_fails_closed_without_a_bridge",
        "posix_only",
        "uses unix domain sockets",
    ),
    MarkerEntry(
        "tests/inner/test_terminal_clipboard.py::test_native_helper_rejects_empty_copies_explicitly",
        "posix_only",
        "uses unix domain sockets",
    ),
    MarkerEntry(
        "tests/inner/test_terminal_clipboard.py::test_listener_rejects_invalid_requests_and_keeps_serving",
        "posix_only",
        "uses unix domain sockets",
    ),
    MarkerEntry(
        "tests/inner/test_terminal_clipboard.py::test_slow_request_has_a_total_deadline",
        "posix_only",
        "uses unix domain sockets",
    ),
    MarkerEntry(
        "tests/inner/test_terminal_clipboard.py::test_close_stops_worker_and_can_restart",
        "posix_only",
        "uses unix domain sockets",
    ),
    MarkerEntry(
        "tests/inner/test_terminal_clipboard.py::test_abandoned_bridge_stops_worker",
        "posix_only",
        "uses unix domain sockets",
    ),
    MarkerEntry(
        "tests/inner/test_terminal_clipboard.py::test_thread_start_failure_cleans_up_socket",
        "posix_only",
        "uses unix domain sockets",
    ),
    MarkerEntry(
        "tests/inner/test_terminal_clipboard.py::test_tmux_failure_is_reported_without_native_fallback",
        "posix_only",
        "needs a POSIX tmux socket path",
    ),
    MarkerEntry(
        "tests/runtime/harnesses/test_human_wait_survives_idle_watchdog.py::test_heartbeat_resets_watchdog_while_elicitation_pending",
        "posix_only",
        "needs POSIX file modes",
    ),
    MarkerEntry(
        "tests/runtime/harnesses/test_human_wait_survives_idle_watchdog.py::test_elicit_counter_brackets_the_pending_wait",
        "posix_only",
        "needs POSIX file modes",
    ),
    MarkerEntry(
        "tests/runtime/harnesses/test_process_manager.py::test_release_terminates_subprocess",
        "posix_only",
        "needs POSIX signals",
    ),
    MarkerEntry(
        "tests/runtime/harnesses/test_process_manager.py::test_get_client_respawns_after_crash",
        "posix_only",
        "needs unix domain sockets",
    ),
    MarkerEntry(
        "tests/runtime/harnesses/test_process_manager.py::test_idle_reaper_releases_stale_entries",
        "posix_only",
        "needs unix domain sockets",
    ),
    MarkerEntry(
        "tests/runtime/harnesses/test_process_manager.py::test_idle_reaper_survives_release_error",
        "posix_only",
        "needs unix domain sockets",
    ),
    MarkerEntry(
        "tests/runtime/harnesses/test_process_manager.py::test_idle_reaper_skips_in_flight_turn",
        "posix_only",
        "needs unix domain sockets",
    ),
    MarkerEntry(
        "tests/runtime/harnesses/test_process_manager.py::test_idle_reaper_disabled_when_timeout_zero",
        "posix_only",
        "needs unix domain sockets",
    ),
    MarkerEntry(
        "tests/runtime/harnesses/test_process_manager.py::test_orphan_sweep_escalates_to_sigkill",
        "posix_only",
        "needs POSIX signals",
    ),
    MarkerEntry(
        "tests/runtime/harnesses/test_scaffold.py::test_session_tool_result_event_resolves_parked_dispatch",
        "posix_only",
        "needs unix domain sockets",
    ),
    MarkerEntry(
        "tests/runtime/harnesses/test_scaffold.py::test_session_tool_result_over_cap_streams_truncated_but_returns_full",
        "posix_only",
        "needs unix domain sockets",
    ),
    MarkerEntry(
        "tests/runtime/harnesses/test_scaffold.py::test_session_tool_result_event_404s_on_conversation_id_mismatch",
        "posix_only",
        "needs unix domain sockets",
    ),
    MarkerEntry(
        "tests/runtime/harnesses/test_scaffold.py::test_session_interrupt_event_cancels_in_flight_turn",
        "posix_only",
        "needs unix domain sockets",
    ),
    MarkerEntry(
        "tests/runtime/harnesses/test_scaffold.py::test_session_approval_event_resolves_elicitation",
        "posix_only",
        "needs unix domain sockets",
    ),
    MarkerEntry(
        "tests/runtime/harnesses/test_scaffold.py::test_session_approval_event_404s_on_conversation_id_mismatch",
        "posix_only",
        "needs unix domain sockets",
    ),
    MarkerEntry(
        "tests/runtime/harnesses/test_scaffold.py::test_session_message_event_without_previous_response_id_injects_active_turn",
        "posix_only",
        "needs unix domain sockets",
    ),
    MarkerEntry(
        "tests/runtime/harnesses/test_scaffold.py::test_interrupt_then_message_without_prev_id_starts_fresh_turn",
        "posix_only",
        "needs unix domain sockets",
    ),
    MarkerEntry(
        "tests/runtime/harnesses/test_scaffold.py::test_interrupt_then_message_with_prev_id_starts_fresh_turn",
        "posix_only",
        "needs unix domain sockets",
    ),
    MarkerEntry(
        "tests/runtime/harnesses/test_scaffold.py::test_session_message_event_in_band_injection",
        "posix_only",
        "needs unix domain sockets",
    ),
    MarkerEntry(
        "tests/inner/test_terminal.py::test_launch_preserves_prompt_and_following_args_real_tmux",
        "posix_only",
        "real tmux uses POSIX sockets and shell scripts",
    ),
    MarkerEntry(
        "tests/inner/test_terminal.py::test_server_survives_inner_process_exit_real_tmux",
        "posix_only",
        "real tmux uses POSIX sockets and shell scripts",
    ),
    MarkerEntry(
        "tests/inner/test_terminal.py::test_exit_history_preserves_error_in_tall_pane_real_tmux",
        "posix_only",
        "real tmux uses POSIX sockets and shell scripts",
    ),
    MarkerEntry(
        "tests/inner/test_terminal.py::test_exit_history_retains_scrolled_startup_error_real_tmux",
        "posix_only",
        "real tmux uses POSIX sockets and shell scripts",
    ),
    MarkerEntry(
        "tests/inner/test_terminal.py::test_exit_history_omits_wrapped_credential_without_its_prefix_real_tmux",
        "posix_only",
        "real tmux uses POSIX sockets and shell scripts",
    ),
    MarkerEntry(
        "tests/harnesses/claude_native/test_claude_native_mcp_controls.py::"
        "test_disabled_servers_are_read_for_the_launch_project",
        "posix_only",
        "Claude Code names projects with '/' on Windows (test_bridge_patches_windows.py)",
    ),
    MarkerEntry(
        "tests/harnesses/claude_native/test_claude_native_mcp_controls.py::"
        "test_project_key_is_the_canonical_git_root_else_the_directory",
        "posix_only",
        "Claude Code names projects with '/' on Windows (test_bridge_patches_windows.py)",
    ),
    MarkerEntry(
        "tests/inner/test_terminal.py::test_create_terminal_instance_propagates_keep_alive_after_exit",
        "posix_only",
        "relies on POSIX tmux behavior",
    ),
    MarkerEntry(
        "tests/inner/test_model_auth.py::test_pinned_interpreter_keeps_original_invocation_path",
        "posix_only",
        "needs symlink privilege",
    ),
    MarkerEntry(
        "tests/inner/test_model_auth.py::test_auth_runtime_rejects_writable_hardlink_alias",
        "posix_only",
        "needs symlink privilege",
    ),
    MarkerEntry(
        "tests/inner/test_model_auth.py::test_auth_runtime_hides_symlink_chain_errors_during_variant_expansion",
        "posix_only",
        "needs symlink privilege",
    ),
    MarkerEntry(
        "tests/inner/test_model_auth.py::test_auth_runtime_rejects_copied_interpreter_base_runtime_alias_before_probe",
        "posix_only",
        "POSIX uid ownership checks; Windows lacks os.getuid",
    ),
    MarkerEntry(
        "tests/inner/test_model_auth.py::test_auth_base_runtime_accepts_venv_without_optional_version",
        "posix_only",
        "POSIX uid ownership checks; Windows lacks os.getuid",
    ),
    MarkerEntry(
        "tests/inner/test_model_auth.py::test_auth_runtime_rejects_indeterminate_venv_home_before_probe",
        "posix_only",
        "needs symlink privilege",
    ),
    MarkerEntry(
        "tests/inner/test_model_auth.py::test_interpreter_rejects_writable_provenance_before_launch",
        "posix_only",
        "needs POSIX file modes and ownership",
    ),
    MarkerEntry(
        "tests/inner/test_model_auth.py::test_interpreter_rejects_foreign_owned_leaf_and_symlink",
        "posix_only",
        "POSIX uid ownership checks; Windows lacks os.getuid",
    ),
    MarkerEntry(
        "tests/inner/test_model_auth.py::test_interpreter_identity_rechecked_before_mint",
        "posix_only",
        "needs symlink privilege",
    ),
    MarkerEntry(
        "tests/inner/test_model_auth.py::test_auth_executable_symlink_loop_reports_a_path_free_error",
        "posix_only",
        "needs symlink privilege",
    ),
    MarkerEntry(
        "tests/inner/test_terminal.py::test_terminal_model_relay_honors_private_opt_in_without_egress_rules",
        "posix_only",
        "needs the L7 egress proxy, which is unavailable on Windows",
    ),
    MarkerEntry(
        "tests/inner/test_terminal.py::test_terminal_model_relay_restores_thinking_only_for_selected_gateway",
        "posix_only",
        "needs the L7 egress proxy, which is unavailable on Windows",
    ),
    MarkerEntry(
        "tests/inner/test_terminal.py::test_terminal_model_relay_rejects_missing_or_wrong_placeholder",
        "posix_only",
        "needs the L7 egress proxy, which is unavailable on Windows",
    ),
    MarkerEntry(
        "tests/inner/test_terminal.py::test_terminal_profile_credential_resolves_during_async_launch",
        "posix_only",
        "needs native tmux terminals, which are unsupported on Windows",
    ),
    MarkerEntry(
        "tests/inner/test_terminal.py::test_failed_terminal_fork_removes_partially_created_private_directory",
        "posix_only",
        "needs native tmux terminals, which are unsupported on Windows",
    ),
    MarkerEntry(
        "tests/terminals/test_launch_failure_cleanup.py::test_missing_tmux_during_spawn_releases_private_resources",
        "posix_only",
        "needs native tmux terminals, which are unsupported on Windows",
    ),
    MarkerEntry(
        "tests/terminals/test_launch_failure_cleanup.py::test_cancelled_launch_reaps_real_tmux",
        "posix_only",
        "needs native tmux terminals, which are unsupported on Windows",
    ),
    MarkerEntry(
        "tests/runner/test_launch_failure.py::test_classifies_signal_exits"
        "[137-None-The agent CLI was killed]",
        "posix_only",
        "POSIX shell 128+N exit status; Windows has no signal.SIGKILL",
    ),
    MarkerEntry(
        "tests/runner/test_launch_failure.py::test_classifies_signal_exits"
        "[134-None-The agent CLI crashed]",
        "posix_only",
        "POSIX shell 128+N exit status; Windows signal.SIGABRT is 22, not 6",
    ),
    MarkerEntry(
        "tests/test_mcp_disabled_servers.py::test_default_config_home",
        "posix_only",
        "overrides HOME, which Windows ignores for the home directory (it uses USERPROFILE)",
    ),
    MarkerEntry(
        "tests/inner/test_model_signer_lifecycle.py"
        "::test_signer_backed_home_is_private_and_outside_workspace",
        "posix_only",
        "requires POSIX private signer-home permissions",
    ),
    MarkerEntry(
        "tests/inner/test_model_signer_lifecycle.py"
        "::test_signer_backed_home_rejects_symlink_temp_root",
        "posix_only",
        "requires POSIX private signer-home permissions",
    ),
    MarkerEntry(
        "tests/runner/test_environment_filesystem.py"
        "::test_content_search_process_boundaries[timeout]",
        "posix_only",
        "fakes ripgrep with an extensionless shebang script, which Windows cannot execute",
    ),
    MarkerEntry(
        "tests/runner/test_environment_filesystem.py"
        "::test_content_search_process_boundaries[long-line]",
        "posix_only",
        "fakes ripgrep with an extensionless shebang script, which Windows cannot execute",
    ),
    MarkerEntry(
        "tests/runner/test_environment_filesystem.py"
        "::test_content_search_read_errors_keep_partial_results",
        "posix_only",
        "denies reads with chmod(0), which does not remove read access on Windows",
    ),
    MarkerEntry(
        "tests/inner/test_os_env_fork.py::TestForkedOSEnvironment",
        "posix_only",
        "copy-on-write helper runs are POSIX-only in the fork (kept since the v0.17 replay)",
    ),
    MarkerEntry(
        "tests/inner/test_bundle_skills.py"
        "::test_stage_contained_bundle_skills_excludes_bundle_credentials",
        "posix_only",
        _CONTAINED_SKILLS,
    ),
    MarkerEntry(
        "tests/inner/test_bundle_skills.py"
        "::test_stage_contained_bundle_skills_materializes_internal_links",
        "posix_only",
        _CONTAINED_SKILLS,
    ),
    MarkerEntry(
        "tests/inner/test_bundle_skills.py::test_stage_contained_bundle_skills_rejects_cycles",
        "posix_only",
        _CONTAINED_SKILLS,
    ),
    MarkerEntry(
        "tests/inner/test_bundle_skills.py"
        "::test_stage_contained_bundle_skills_rejects_escaping_symlinks[config]",
        "posix_only",
        _CONTAINED_SKILLS,
    ),
    MarkerEntry(
        "tests/inner/test_bundle_skills.py"
        "::test_stage_contained_bundle_skills_rejects_escaping_symlinks[directory]",
        "posix_only",
        _CONTAINED_SKILLS,
    ),
    MarkerEntry(
        "tests/inner/test_bundle_skills.py"
        "::test_stage_contained_bundle_skills_rejects_hardlinked_configuration",
        "posix_only",
        _CONTAINED_SKILLS,
    ),
    MarkerEntry(
        "tests/inner/test_bundle_skills.py"
        "::test_stage_contained_bundle_skills_rejects_special_files",
        "posix_only",
        "needs POSIX FIFOs",
    ),
    MarkerEntry(
        "tests/inner/test_bundle_skills.py"
        "::test_stage_contained_bundle_skills_requires_a_fresh_destination",
        "posix_only",
        _CONTAINED_SKILLS,
    ),
    MarkerEntry(
        "tests/inner/test_bundle_skills.py"
        "::test_stage_contained_bundle_skills_without_skills_is_manifest_only",
        "posix_only",
        _CONTAINED_SKILLS,
    ),
    MarkerEntry(
        "tests/inner/test_claude_model_access.py"
        "::test_auth_runtime_writes_are_rejected_before_refresh",
        "posix_only",
        _W082_MODEL_ACCESS,
    ),
    MarkerEntry(
        "tests/inner/test_claude_model_access.py"
        "::test_databricks_auth_pins_the_trusted_executable_before_worker_start",
        "posix_only",
        _W082_MODEL_ACCESS,
    ),
    MarkerEntry(
        "tests/inner/test_claude_model_access.py"
        "::test_host_oauth_file_is_reread_without_exposing_refresh_token",
        "posix_only",
        _W082_MODEL_ACCESS,
    ),
    MarkerEntry(
        "tests/inner/test_claude_model_access.py"
        "::test_oauth_reread_revalidates_aliases_and_file_type",
        "posix_only",
        _W082_MODEL_ACCESS,
    ),
    MarkerEntry(
        "tests/inner/test_claude_model_access.py"
        "::test_private_oauth_symlink_is_protected_and_atomic_rotation_works",
        "posix_only",
        _W082_MODEL_ACCESS,
    ),
    MarkerEntry(
        "tests/inner/test_claude_model_access.py"
        "::test_profile_auth_protects_pth_imports_without_rerunning_startup_hooks",
        "posix_only",
        _W082_MODEL_ACCESS,
    ),
    MarkerEntry(
        "tests/inner/test_claude_model_access.py"
        "::test_profile_auth_readonly_separate_runtime_ignores_hostile_pythonpath",
        "posix_only",
        _W082_MODEL_ACCESS,
    ),
    MarkerEntry(
        "tests/inner/test_claude_model_access.py"
        "::test_profile_auth_rejects_hardlinked_pth_before_startup_probe",
        "posix_only",
        _W082_MODEL_ACCESS,
    ),
    MarkerEntry(
        "tests/inner/test_claude_model_access.py"
        "::test_profile_auth_rejects_unsupported_script_runtime",
        "posix_only",
        _W082_MODEL_ACCESS,
    ),
    MarkerEntry(
        "tests/inner/test_claude_model_access.py"
        "::test_profile_auth_snapshots_and_protects_selected_databricks_config",
        "posix_only",
        _W082_MODEL_ACCESS,
    ),
    MarkerEntry(
        "tests/inner/test_claude_model_access.py"
        "::test_relative_config_dir_provenance_uses_session_cwd[sdk_constructor]",
        "posix_only",
        _W082_MODEL_ACCESS,
    ),
    MarkerEntry(
        "tests/inner/test_claude_model_access.py"
        "::test_terminal_inherits_automatic_model_access_only_when_sandboxed[explicit-sdk-factory]",
        "posix_only",
        _W082_MODEL_ACCESS,
    ),
    MarkerEntry(
        "tests/inner/test_claude_model_access.py"
        "::test_terminal_inherits_automatic_model_access_only_when_sandboxed[implicit-sdk-resolver-inherited]",
        "posix_only",
        _W082_MODEL_ACCESS,
    ),
    MarkerEntry(
        "tests/inner/test_claude_model_access.py"
        "::test_terminal_inherits_automatic_model_access_only_when_sandboxed[implicit-sdk-factory]",
        "posix_only",
        _W082_MODEL_ACCESS,
    ),
    MarkerEntry(
        "tests/inner/test_claude_model_access.py"
        "::test_terminal_inherits_automatic_model_access_only_when_sandboxed[protected-sdk-fork]",
        "posix_only",
        _W082_MODEL_ACCESS,
    ),
    MarkerEntry(
        "tests/inner/test_claude_sdk_executor.py"
        "::TestConstructor::test_os_env_spec_wraps_cli_and_enables_native_tools",
        "posix_only",
        _JOBOBJECT_POLICY,
    ),
    MarkerEntry(
        "tests/inner/test_claude_sdk_executor.py"
        "::TestConstructor::test_prepare_claude_cli_path_adds_internal_roots_to_read_allowlist",
        "posix_only",
        "compares a POSIX launcher path string",
    ),
    MarkerEntry(
        "tests/inner/test_claude_sdk_executor.py"
        "::test_prepare_claude_cli_path_probe_passes_target_and_still_wraps[default]",
        "posix_only",
        "compares a POSIX launcher path string",
    ),
    MarkerEntry(
        "tests/inner/test_claude_sdk_executor.py"
        "::test_prepare_claude_cli_path_probe_passes_target_and_still_wraps[default_allow_network]",
        "posix_only",
        "compares a POSIX launcher path string",
    ),
    MarkerEntry(
        "tests/inner/test_claude_sdk_executor.py"
        "::test_prepare_claude_cli_path_probe_passes_target_and_still_wraps[spec_relative]",
        "posix_only",
        "compares a POSIX launcher path string",
    ),
    MarkerEntry(
        "tests/inner/test_claude_sdk_executor.py"
        "::test_sandboxed_retry_policy_reaches_relay_header_deadline",
        "posix_only",
        _JOBOBJECT_POLICY,
    ),
    MarkerEntry(
        "tests/inner/test_claude_sdk_executor.py"
        "::test_sandboxed_sdk_exposes_bash_for_skill_expansion",
        "posix_only",
        _JOBOBJECT_POLICY,
    ),
    MarkerEntry(
        "tests/inner/test_claude_worker_containment.py"
        "::test_brokered_model_access_requires_worker_environment",
        "posix_only",
        _W082_MODEL_ACCESS,
    ),
    MarkerEntry(
        "tests/inner/test_claude_worker_containment.py"
        "::test_inactive_policy_cannot_silently_disable_a_requested_sandbox",
        "posix_only",
        _W082_MODEL_ACCESS,
    ),
    MarkerEntry(
        "tests/inner/test_claude_worker_containment.py"
        "::test_missing_cli_cannot_delegate_uncontained_discovery_to_the_sdk",
        "posix_only",
        _W082_MODEL_ACCESS,
    ),
    MarkerEntry(
        "tests/inner/test_claude_worker_containment.py"
        "::test_sdk_bundled_cli_uses_the_same_required_sandbox",
        "posix_only",
        _W082_MODEL_ACCESS,
    ),
    MarkerEntry(
        "tests/inner/test_claude_worker_containment.py"
        "::test_worker_uses_the_resolved_workspace_for_policy_and_spawn",
        "posix_only",
        _W082_MODEL_ACCESS,
    ),
    MarkerEntry(
        "tests/inner/test_launcher_integrity.py"
        "::test_framework_shared_runtime_hardlink_is_trusted",
        "posix_only",
        _POSIX_LAUNCHER_RUNTIME,
    ),
    MarkerEntry(
        "tests/inner/test_launcher_integrity.py"
        "::test_launcher_rejects_hardlink_moved_out_of_workspace_during_scan",
        "posix_only",
        _POSIX_LAUNCHER_RUNTIME,
    ),
    MarkerEntry(
        "tests/inner/test_launcher_integrity.py"
        "::test_launcher_rejects_writable_hardlink_to_startup_import",
        "posix_only",
        _POSIX_LAUNCHER_RUNTIME,
    ),
    MarkerEntry(
        "tests/inner/test_launcher_integrity.py"
        "::test_runner_added_parent_import_path_remains_writable",
        "posix_only",
        _POSIX_LAUNCHER_RUNTIME,
    ),
    MarkerEntry(
        "tests/inner/test_launcher_integrity.py"
        "::test_trusted_inode_scan_follows_directory_symlinks_without_loop",
        "posix_only",
        _POSIX_LAUNCHER_RUNTIME,
    ),
    MarkerEntry(
        "tests/inner/test_os_env.py::test_mutation_send_failure_requires_an_explicit_retry[none]",
        "posix_only",
        "cmd.exe echo keeps the space before the redirect",
    ),
    MarkerEntry(
        "tests/inner/test_pi_claude_plugins.py"
        "::test_enabled_plugin_skills_and_namespaced_commands",
        "posix_only",
        _PI_PLUGIN_COMMANDS,
    ),
    MarkerEntry(
        "tests/inner/test_pi_claude_plugins.py::test_frontmatter_name_renames_a_plugin_command",
        "posix_only",
        _PI_PLUGIN_COMMANDS,
    ),
    MarkerEntry(
        "tests/inner/test_pi_claude_plugins.py::test_non_list_user_setting_is_left_alone",
        "posix_only",
        _PI_PLUGIN_COMMANDS,
    ),
    MarkerEntry(
        "tests/inner/test_pi_claude_plugins.py::test_overlong_generated_command_name_is_skipped",
        "posix_only",
        _PI_PLUGIN_COMMANDS,
    ),
    MarkerEntry(
        "tests/inner/test_pi_claude_plugins.py"
        "::test_pi_manifest_plugin_loads_as_package_and_keeps_commands",
        "posix_only",
        _PI_PLUGIN_COMMANDS,
    ),
    MarkerEntry(
        "tests/inner/test_pi_claude_plugins.py"
        "::test_same_command_from_two_marketplaces_keeps_the_first",
        "posix_only",
        _PI_PLUGIN_COMMANDS,
    ),
    MarkerEntry(
        "tests/inner/test_pi_claude_plugins.py::test_symlinks_are_never_bridged",
        "posix_only",
        _PI_PLUGIN_COMMANDS,
    ),
    MarkerEntry(
        "tests/inner/test_pi_claude_plugins.py"
        "::test_unusable_metadata_is_skipped_without_blocking[command-symlink]",
        "posix_only",
        _PI_PLUGIN_COMMANDS,
    ),
    MarkerEntry(
        "tests/inner/test_pi_claude_plugins.py"
        "::test_unusable_metadata_is_skipped_without_blocking[command-oversize]",
        "posix_only",
        _PI_PLUGIN_COMMANDS,
    ),
    MarkerEntry(
        "tests/inner/test_pi_claude_plugins.py"
        "::test_unusable_metadata_is_skipped_without_blocking[command-directory]",
        "posix_only",
        _PI_PLUGIN_COMMANDS,
    ),
    MarkerEntry(
        "tests/inner/test_pi_claude_plugins.py::test_user_entries_claim_by_exact_resolved_path",
        "posix_only",
        _PI_PLUGIN_COMMANDS,
    ),
    MarkerEntry(
        "tests/inner/test_pi_claude_plugins.py::test_user_entry_table[tilde-skills]",
        "posix_only",
        _WINDOWS_EXPANDUSER,
    ),
    *(
        MarkerEntry(
            f"tests/inner/test_copilot_harness.py::{name}",
            "posix_only",
            "the fork refuses the Databricks Copilot gateway on Windows "
            "(tests/inner/test_copilot_gateway_windows.py)",
        )
        for name in (
            "test_gateway_config_derives_host_and_token_command_from_profile",
            "test_gateway_without_resolvable_host_fails_with_guidance",
            "test_gateway_with_malformed_databrickscfg_does_not_leak_its_contents",
            "test_build_executor_threads_gateway",
        )
    ),
    *(
        MarkerEntry(
            "tests/inner/test_launcher_target_environment.py::"
            f"test_reexec_transports_payload_path_without_reading_values[{runtime}]",
            "posix_only",
            _POSIX_LAUNCHER_RUNTIME,
        )
        for runtime in ("linux_bwrap", "darwin_seatbelt")
    ),
    MarkerEntry(
        "tests/inner/test_terminal.py::test_oversized_launch_script_is_private_and_removed_on_failure",
        "posix_only",
        "asserts the tmux launch script's POSIX 0o700 mode; Windows panes launch through psmux",
    ),
    MarkerEntry(
        "tests/inner/test_databricks_executor.py::"
        "test_a_databricks_config_file_alone_consults_the_sdk",
        "posix_only",
        "points HOME at a temporary ~/.databrickscfg; Windows Path.home() reads USERPROFILE",
    ),
    MarkerEntry(
        "tests/inner/test_pi_claude_plugins.py::test_user_entry_table[tilde-packages]",
        "posix_only",
        _WINDOWS_EXPANDUSER,
    ),
    MarkerEntry(
        "tests/inner/test_pi_claude_plugins.py::test_user_entry_table[relative-commands]",
        "posix_only",
        _PI_PLUGIN_COMMANDS,
    ),
    MarkerEntry(
        "tests/inner/test_pi_claude_plugins.py::test_user_entry_table[prefixed-commands]",
        "posix_only",
        _PI_PLUGIN_COMMANDS,
    ),
    MarkerEntry(
        "tests/inner/test_pi_claude_plugins.py::test_user_entry_table[tilde_unknown_user-skills]",
        "posix_only",
        _WINDOWS_EXPANDUSER,
    ),
    MarkerEntry(
        "tests/inner/test_pi_claude_plugins.py"
        "::test_user_entry_table[tilde_unknown_user-packages]",
        "posix_only",
        _WINDOWS_EXPANDUSER,
    ),
    MarkerEntry(
        "tests/inner/test_pi_claude_plugins.py"
        "::test_user_entry_table[tilde_unknown_user-commands]",
        "posix_only",
        _PI_PLUGIN_COMMANDS,
    ),
    MarkerEntry(
        "tests/inner/test_pi_claude_plugins.py::test_user_entry_table[symlink_loop-commands]",
        "posix_only",
        _PI_PLUGIN_COMMANDS,
    ),
    MarkerEntry(
        "tests/inner/test_pi_claude_plugins.py::test_user_entry_table[nul-commands]",
        "posix_only",
        _PI_PLUGIN_COMMANDS,
    ),
    MarkerEntry(
        "tests/inner/test_sandbox.py::test_exec_launcher_accepts_dedicated_scratch_directory",
        "posix_only",
        _POSIX_LAUNCHER_RUNTIME,
    ),
    MarkerEntry(
        "tests/inner/test_sandbox.py::test_exec_launcher_freezes_phoenix_proc_choice",
        "posix_only",
        _POSIX_LAUNCHER_RUNTIME,
    ),
    *(
        MarkerEntry(
            f"tests/terminals/test_query_replies.py::{name}",
            "posix_only",
            "the query-reply probe runs /bin/sh, stty and cat; Windows skips it",
        )
        for name in (
            "test_probe_finds_the_queries_every_supported_tmux_answers",
            "test_probe_runs_once_per_tmux_binary",
            "test_probe_gives_up_on_a_hanging_tmux_and_reaps_it",
        )
    ),
    MarkerEntry(
        "tests/harnesses/claude_native/test_claude_native_lifecycle.py"
        "::test_session_end_is_source_timed_private_and_independent_of_debug_capture",
        "posix_only",
        "needs POSIX file modes",
    ),
    MarkerEntry(
        "tests/harnesses/claude_native/test_claude_native_lifecycle.py"
        "::test_lifecycle_lock_is_private_while_writing_evidence",
        "posix_only",
        "needs POSIX file modes",
    ),
    MarkerEntry(
        "tests/harnesses/claude_native/test_claude_native_lifecycle.py"
        "::test_lifecycle_reader_rejects_linked_nonregular_and_oversize_input[fifo]",
        "posix_only",
        "needs os.mkfifo",
    ),
    MarkerEntry(
        "tests/harnesses/claude_native/test_claude_native_lifecycle.py"
        "::test_generated_session_end_command_records_evidence_in_an_isolated_process",
        "posix_only",
        _HOOK_SH,
    ),
    MarkerEntry(
        "tests/test_native_cost_popup.py"
        "::test_tmux_last_client_input_at_tracks_keypresses_not_control_clients",
        "posix_only",
        "imports fcntl and drives a POSIX pty",
    ),
    # tests/e2e_ui/chat/test_claude_native_slow_ready_first_prompt.py
    MarkerEntry(
        "tests/e2e_ui/chat/test_claude_native_slow_ready_first_prompt.py::test_slow_ready_wrapper_waits_for_delivery",
        "posix_only",
        "POSIX-only behavior",
    ),
    MarkerEntry(
        "tests/e2e_ui/chat/test_claude_native_slow_ready_first_prompt.py::test_claude_native_first_prompt_survives_slow_terminal_boot",
        "posix_only",
        "POSIX-only behavior",
    ),
    # tests/harnesses/claude_native/test_claude_native_bridge_fork.py
    MarkerEntry(
        "tests/harnesses/claude_native/test_claude_native_bridge_fork.py::test_ensure_trusted_updates_claude_windows_key_only",
        "windows_only",
        "Windows project key spelling",
    ),
    MarkerEntry(
        "tests/harnesses/claude_native/test_claude_native_bridge_fork.py::test_ensure_trusted_preserves_posix_backslash_in_workspace_name",
        "posix_only",
        "Literal backslashes are POSIX filename characters",
    ),
    # tests/harnesses/claude_native/test_claude_native_slow_ready.py
    MarkerEntry(
        "tests/harnesses/claude_native/test_claude_native_slow_ready.py::test_first_message_survives_slow_terminal_startup",
        "posix_only",
        "POSIX-only behavior",
    ),
    MarkerEntry(
        "tests/harnesses/claude_native/test_claude_native_slow_ready.py::test_slash_command_waits_for_a_silently_booting_terminal",
        "posix_only",
        "POSIX-only behavior",
    ),
    # tests/host/test_connect.py
    MarkerEntry(
        "tests/host/test_connect_windows.py::test_handle_list_dir_skips_unbrowsable_windows_junction",
        "windows_only",
        "Windows-only behavior",
    ),
    # tests/inner/test_copy_on_write.py
    MarkerEntry(
        "tests/inner/test_copy_on_write.py::test_keeper_entrypoint_reports_ready_and_exits_on_owner_eof",
        "posix_only",
        "the keeper subprocess requires Linux tmpfs user xattrs",
    ),
    MarkerEntry(
        "tests/inner/test_copy_on_write.py::test_stale_namespace_closes_pinned_descriptors",
        "posix_only",
        "namespace pinning uses Linux /proc and O_DIRECTORY descriptors",
    ),
    # tests/inner/test_model_signer_lifecycle_fork.py
    MarkerEntry(
        "tests/inner/test_model_signer_lifecycle_fork.py::test_windows_signer_home_refuses_before_worker_spawn",
        "windows_only",
        "Windows private signer-home refusal",
    ),
    # Windows process fixes: upstream tests asserting POSIX shell auth text
    MarkerEntry(
        "tests/inner/test_codex_executor.py::TestCodexExecutor::test_codex_config_overrides_neutralize_toml_breakout",
        "posix_only",
        "asserts the POSIX sh -c / printf auth command; Windows runs a Python command",
    ),
    MarkerEntry(
        "tests/inner/test_codex_executor.py::TestCodexExecutor::test_constructor_databricks_flag_with_profile_uses_profile_credentials",
        "posix_only",
        "asserts the POSIX sh -c / printf auth command; Windows runs a Python command",
    ),
    MarkerEntry(
        "tests/inner/test_codex_executor.py::TestCodexExecutor::test_databricks_codex_config_overrides",
        "posix_only",
        "asserts the POSIX sh -c / printf auth command; Windows runs a Python command",
    ),
    MarkerEntry(
        "tests/inner/test_codex_executor.py::test_brokered_home_contains_only_generated_gateway_config",
        "posix_only",
        "asserts the POSIX sh -c / printf auth command; Windows runs a Python command",
    ),
    MarkerEntry(
        "tests/inner/test_codex_executor.py::test_embedded_codex_materializes_provider_auth_outside_argv",
        "posix_only",
        "asserts the POSIX sh -c / printf auth command; Windows runs a Python command",
    ),
    MarkerEntry(
        "tests/inner/test_databricks_auth_command.py::test_an_explicit_fallback_is_not_overridden_by_the_broker",
        "posix_only",
        "asserts the POSIX databricks token script; Windows mints through Python",
    ),
    MarkerEntry(
        "tests/inner/test_databricks_auth_command.py::test_an_explicit_fallback_still_chains_the_sdk_mint",
        "posix_only",
        "asserts the POSIX databricks token script; Windows mints through Python",
    ),
    MarkerEntry(
        "tests/inner/test_databricks_auth_command.py::test_no_sidecar_falls_back_to_the_sdk_mint_not_the_broker",
        "posix_only",
        "asserts the POSIX databricks token script; Windows mints through Python",
    ),
    MarkerEntry(
        "tests/inner/test_databricks_auth_command.py::test_the_broker_sidecar_becomes_the_fallback_for_the_connected_workspace",
        "posix_only",
        "asserts the POSIX databricks token script; Windows mints through Python",
    ),
    MarkerEntry(
        "tests/inner/test_databricks_auth_command.py::test_the_connect_profile_tries_the_broker_then_the_sdk_fallback",
        "posix_only",
        "asserts the POSIX databricks token script; Windows mints through Python",
    ),
    MarkerEntry(
        "tests/inner/test_databricks_auth_command.py::test_the_generated_helper_selects_by_profile_when_one_is_named",
        "posix_only",
        "asserts the POSIX databricks token script; Windows mints through Python",
    ),
    MarkerEntry(
        "tests/inner/test_databricks_auth_command.py::test_the_sdk_fallback_selects_by_host_when_no_profile",
        "posix_only",
        "asserts the POSIX databricks token script; Windows mints through Python",
    ),
    MarkerEntry(
        "tests/inner/test_proc_and_platform.py::test_normalize_interactive_shells_filters_and_deduplicates",
        "posix_only",
        "asserts POSIX shell names; Windows offers pwsh, powershell, cmd and Git Bash",
    ),
    MarkerEntry(
        "tests/runner/test_session_resources.py::test_create_terminal_rejects_unavailable_native_shell",
        "posix_only",
        "relies on a POSIX $SHELL path; Windows shells resolve by name",
    ),
    MarkerEntry(
        "tests/test_native_codex_provider.py::test_native_codex_inline_api_key_routes_to_declared_endpoint",
        "posix_only",
        "asserts the POSIX sh -c / printf auth command; Windows runs a Python command",
    ),
    MarkerEntry(
        "tests/test_native_codex_provider.py::test_native_codex_resolved_api_key_preserves_literal_dollars",
        "posix_only",
        "asserts the POSIX sh -c / printf auth command; Windows runs a Python command",
    ),
    MarkerEntry(
        "tests/test_native_codex_provider.py::test_provider_codex_overrides_coerce_chat_wire_to_responses",
        "posix_only",
        "asserts the POSIX sh -c / printf auth command; Windows runs a Python command",
    ),
    MarkerEntry(
        "tests/test_native_codex_provider.py::test_resolve_native_codex_launch_ambient_key_routes",
        "posix_only",
        "asserts the POSIX sh -c / printf auth command; Windows runs a Python command",
    ),
    MarkerEntry(
        "tests/test_native_codex_provider.py::test_resolve_native_codex_launch_key_default_routes_via_overrides",
        "posix_only",
        "asserts the POSIX sh -c / printf auth command; Windows runs a Python command",
    ),
    MarkerEntry(
        "tests/test_native_codex_provider.py::test_spec_provider_auth_routes_when_machine_has_nothing",
        "posix_only",
        "asserts the POSIX sh -c / printf auth command; Windows runs a Python command",
    ),
    MarkerEntry(
        "tests/server/integration/test_session_worktree_delete.py::"
        "test_windows_sharing_limit_preserves_worktree",
        "skip",
        "deliberate on every OS: the fork bounds the sharer check for Windows-style workspace "
        "paths by real sharers, so unrelated sessions no longer keep a worktree; the path, not "
        "the server OS, selects it (covered by tests/stores/test_windows_workspace_sharers.py)",
    ),
    MarkerEntry(
        "tests/inner/test_copilot_executor.py::test_native_permission_policy_normalizes_arguments",
        "posix_only",
        "Windows names a Copilot shell request PowerShell "
        "(covered by tests/inner/test_copilot_executor_windows.py)",
    ),
    MarkerEntry(
        "tests/inner/test_copilot_executor.py::test_native_write_path_normalization",
        "posix_only",
        "expects native separators for paths outside the worktree; Windows policies get the "
        "'/' form (covered by tests/inner/test_copilot_executor_windows.py)",
    ),
    MarkerEntry(
        "tests/inner/test_copilot_executor.py::"
        "test_invalid_native_requests_rejected_before_policy_and_approval",
        "posix_only",
        "refuses 'dir\\target.txt'; on Windows a backslash is the separator Copilot uses "
        "(covered by tests/inner/test_copilot_executor_windows.py)",
    ),
    # Rolling merge 2026-12-15: upstream behaviour that differs on Windows by design.
    MarkerEntry(
        "tests/inner/test_claude_sdk_executor.py::test_history_reload_replays_the_reference_line",
        "posix_only",
        "large text uploads stay inline on Windows: no no-follow write primitives for the "
        "workspace uploads folder (missing Windows feature)",
    ),
    MarkerEntry(
        "tests/inner/test_claude_sdk_executor.py::"
        "test_large_text_upload_reaches_a_sandbox_that_shows_the_uploads_folder",
        "posix_only",
        "large text uploads stay inline on Windows: no no-follow write primitives for the "
        "workspace uploads folder (missing Windows feature)",
    ),
    MarkerEntry(
        "tests/inner/test_claude_sdk_executor.py::"
        "test_large_text_upload_reaches_the_model_as_a_workspace_file",
        "posix_only",
        "large text uploads stay inline on Windows: no no-follow write primitives for the "
        "workspace uploads folder (missing Windows feature)",
    ),
    MarkerEntry(
        "tests/inner/test_claude_sdk_executor.py::"
        "test_non_utf8_text_upload_is_written_as_the_text_the_model_would_read",
        "posix_only",
        "large text uploads stay inline on Windows: no no-follow write primitives for the "
        "workspace uploads folder (missing Windows feature)",
    ),
    MarkerEntry(
        "tests/inner/test_claude_sdk_executor.py::"
        "test_resumed_client_delivers_an_upload_sent_after_tool_history",
        "posix_only",
        "large text uploads stay inline on Windows: no no-follow write primitives for the "
        "workspace uploads folder (missing Windows feature)",
    ),
    MarkerEntry(
        "tests/inner/test_claude_sdk_executor.py::"
        "test_resumed_client_delivers_only_the_new_upload",
        "posix_only",
        "large text uploads stay inline on Windows: no no-follow write primitives for the "
        "workspace uploads folder (missing Windows feature)",
    ),
    MarkerEntry(
        "tests/inner/test_claude_sdk_executor.py::"
        "test_single_line_upload_needs_a_shell_to_be_read_in_parts[True-input_text]",
        "posix_only",
        "large text uploads stay inline on Windows: no no-follow write primitives for the "
        "workspace uploads folder (missing Windows feature)",
    ),
    MarkerEntry(
        "tests/inner/test_claude_sdk_executor.py::test_text_upload_budget_boundary[over-budget]",
        "posix_only",
        "large text uploads stay inline on Windows: no no-follow write primitives for the "
        "workspace uploads folder (missing Windows feature)",
    ),
    MarkerEntry(
        "tests/inner/test_claude_sdk_executor.py::"
        "test_text_upload_budget_boundary[together-over-budget]",
        "posix_only",
        "large text uploads stay inline on Windows: no no-follow write primitives for the "
        "workspace uploads folder (missing Windows feature)",
    ),
    MarkerEntry(
        "tests/inner/test_claude_sdk_executor.py::"
        "test_upload_with_unsafe_filename_is_delivered_under_a_safe_name",
        "posix_only",
        "large text uploads stay inline on Windows: no no-follow write primitives for the "
        "workspace uploads folder (missing Windows feature)",
    ),
    MarkerEntry(
        "tests/inner/test_genie_executor.py::TestConfigOverridesInFile::"
        "test_session_skills_come_from_its_own_home[codex]",
        "posix_only",
        "fakes the home through HOME; Windows reads USERPROFILE, so the user's real skills appear",
    ),
    MarkerEntry(
        "tests/inner/test_native_attachments.py::"
        "test_workspace_attachment_lands_in_uploads_folder_and_leaves_git_clean",
        "posix_only",
        "Windows has no no-follow write primitives, so large text uploads stay inline "
        "instead of being saved to the workspace (missing Windows feature)",
    ),
    MarkerEntry(
        "tests/inner/test_native_attachments.py::"
        "test_workspace_attachment_drops_leading_dots_so_sandboxes_show_it",
        "posix_only",
        "Windows has no no-follow write primitives, so large text uploads stay inline "
        "instead of being saved to the workspace (missing Windows feature)",
    ),
    MarkerEntry(
        "tests/inner/test_native_attachments.py::"
        "test_unnamed_workspace_attachment_keeps_one_name_per_content",
        "posix_only",
        "Windows has no no-follow write primitives, so large text uploads stay inline "
        "instead of being saved to the workspace (missing Windows feature)",
    ),
    MarkerEntry(
        "tests/inner/test_native_attachments.py::"
        "test_workspace_attachment_reference_line_opens_with_the_attached_marker",
        "posix_only",
        "builds the reference line from the POSIX path /repo, which Windows renders as \\repo",
    ),
    MarkerEntry(
        "tests/inner/test_native_attachments.py::"
        "test_attachments_are_not_written_without_no_follow_primitives",
        "posix_only",
        "Windows places attachments through non-reparse handles instead of the removed "
        "primitives (covered by tests/inner/test_windows_attachments.py)",
    ),
    MarkerEntry(
        "tests/harnesses/claude_native/test_claude_native_hook.py::"
        "test_mcp_elicitation_hook_forwards_form_and_returns_verdict",
        "posix_only",
        "reads the POSIX hook command; Windows rewrites the Elicitation hook to argv form, "
        "and the hook itself answers the same on Windows",
    ),
    MarkerEntry(
        "tests/test_workspace_fs.py::test_list_directory_stats_only_the_page_and_one_lookahead",
        "posix_only",
        "expects native separators in nested entry ids; the fork lists '/' on every host",
    ),
    MarkerEntry(
        "tests/onboarding/test_harness_readiness.py::"
        "test_genie_readiness_honors_the_genie_path_override[True-True]",
        "posix_only",
        "uses a #!/bin/sh script as the genie binary, which Windows cannot run",
    ),
    MarkerEntry(
        "tests/inner/test_copilot_executor.py::test_permission_policy_deny_rejects_native_tool",
        "posix_only",
        "Windows names a Copilot shell request PowerShell "
        "(covered by tests/inner/test_copilot_executor_windows.py)",
    ),
    MarkerEntry(
        "tests/inner/test_os_env.py::test_shell_command_does_not_see_omnigent_project_root",
        "posix_only",
        "echoes %PYTHONPATH% in cmd.exe; Windows runs the built-in shell in PowerShell "
        "(covered by tests/inner/test_windows_os_shell.py)",
    ),
    MarkerEntry(
        "tests/inner/test_acp_executor.py::test_end_to_end_against_fake_acp_agent",
        "posix_only",
        "Windows names an ACP execute request PowerShell "
        "(covered by tests/inner/test_acp_executor_windows.py)",
    ),
    MarkerEntry(
        "tests/tools/builtins/test_terminal_cwd_override_containment.py::"
        "test_symlink_loop_override_is_refused_without_hanging[docs]",
        "posix_only",
        _LOOP_LEAVES_ROOT,
    ),
    MarkerEntry(
        "tests/tools/builtins/test_terminal_cwd_override_containment.py::"
        "test_symlink_loop_override_is_refused_without_hanging[docs/anything]",
        "posix_only",
        _LOOP_LEAVES_ROOT,
    ),
    MarkerEntry(
        "tests/tools/builtins/test_terminal_cwd_override_containment.py::"
        "test_launch_tool_refuses_a_loop_whatever_the_sandbox[sandboxed]",
        "posix_only",
        _LOOP_LEAVES_ROOT,
    ),
    MarkerEntry(
        "tests/tools/builtins/test_terminal_cwd_override_containment.py::"
        "test_launch_tool_refuses_a_loop_whatever_the_sandbox[unsandboxed]",
        "posix_only",
        "no loop to refuse: docs opens as the home folder, which an unsandboxed terminal may use",
    ),
    MarkerEntry(
        "tests/tools/builtins/test_terminal_cwd_override_containment.py::"
        "test_sandbox_decision_is_the_one_the_refusal_relies_on",
        "posix_only",
        "resolves a linux_bwrap sandbox, which is Linux only",
    ),
    MarkerEntry(
        "tests/e2e_ui/approvals/test_factory_answered_prompt_clears.py",
        "skip",
        "on every OS until the next integration: it waits for a status badge on a Team row, "
        "which upstream renders only with pinned roles (#19019) and the Team row spinner "
        "(#19098); v0.27.0 shows a text badge there",
    ),
    MarkerEntry(
        "tests/e2e_ui/approvals/test_native_claude_question.py::"
        "test_native_question_reaches_chat_and_returns_to_claude[chromium-terminal-timeout]",
        "skip",
        "deliberate on every OS: it fakes the timeout with another server address in the bridge "
        "folder, which the fork's hooks do not believe "
        "(covered by tests/server/integration/test_fork_claude_question_wait.py)",
    ),
)


# Here-documents are now classified instead of refused (W-202).
_W202_HEREDOC_CASES = (
    (
        "tests/policies/builtins/test_shell_segments.py"
        "::test_unsupported_shell_syntax_requires_approval[-cat "
        "<<DATA\\ntoday's status\\nDATA\\necho done-completed5]"
    ),
    (
        "tests/policies/builtins/test_shell_segments.py"
        "::test_unsupported_shell_syntax_requires_approval[-cat "
        "<<'DATA'\\nplain text\\nDATA-completed6]"
    ),
    (
        "tests/policies/builtins/test_shell_segments.py"
        "::test_unsupported_shell_syntax_requires_approval[-cat "
        "<<-DATA\\n\\tplain text\\n\\tDATA-completed7]"
    ),
    (
        "tests/policies/builtins/test_shell_segments.py"
        "::test_unsupported_shell_syntax_requires_approval[echo first; -cat "
        "<<DATA\\ntoday's status\\nDATA\\necho done-completed5]"
    ),
    (
        "tests/policies/builtins/test_shell_segments.py"
        "::test_unsupported_shell_syntax_requires_approval[echo first; -cat "
        "<<'DATA'\\nplain text\\nDATA-completed6]"
    ),
    (
        "tests/policies/builtins/test_shell_segments.py"
        "::test_unsupported_shell_syntax_requires_approval[echo first; -cat "
        "<<-DATA\\n\\tplain text\\n\\tDATA-completed7]"
    ),
    (
        "tests/policies/builtins/test_shell_segments.py"
        "::test_opaque_regions_preserve_only_completed_segments[cat <<'DATA'; "
        "echo same\\nquoted ) body\\nDATA\\necho next-completed10]"
    ),
    (
        "tests/policies/builtins/test_shell_segments.py"
        "::test_opaque_regions_preserve_only_completed_segments[cat "
        "<<-DATA\\n\\tplain text\\n\\tDATA\\necho next-completed11]"
    ),
    (
        "tests/policies/builtins/test_shell_segments.py"
        "::test_opaque_regions_preserve_only_completed_segments[cat <<ONE "
        "<<TWO\\nfirst\\nONE\\nsecond\\nTWO\\necho next-completed12]"
    ),
    (
        "tests/policies/builtins/test_shell_segments.py"
        "::test_opaque_regions_preserve_only_completed_segments[cat "
        "<<DATA\\nunterminated body-completed15]"
    ),
    (
        "tests/policies/builtins/test_github.py"
        "::test_unsupported_shell_syntax_asks_even_for_benign_commands[cat "
        "<<DATA\\ntoday's status\\nDATA\\necho done]"
    ),
    (
        "tests/policies/builtins/test_github.py"
        "::test_completed_segments_are_classified_across_unsupported_regions"
        "[cat <<DATA\\nplain text\\nDATA\\n{read}-True-ASK]"
    ),
    (
        "tests/policies/builtins/test_working_dir.py"
        "::test_unsupported_shell_syntax_takes_configured_action[deny-DENY-cat "
        "<<DATA\\ntoday's status\\nDATA\\necho done]"
    ),
    (
        "tests/policies/builtins/test_working_dir.py"
        "::test_unsupported_shell_syntax_takes_configured_action[ask-ASK-cat "
        "<<DATA\\ntoday's status\\nDATA\\necho done]"
    ),
)
MARKER_ENTRIES = MARKER_ENTRIES + tuple(
    MarkerEntry(
        case,
        "skip",
        "deliberate on every OS: the fork classifies POSIX here-documents instead of "
        "refusing them, and upstream pins the refusal "
        "(covered by tests/policies/builtins/test_shell_heredocs_fork.py)",
    )
    for case in _W202_HEREDOC_CASES
)

# Local Windows failures triaged under W-163: each asserts a POSIX literal or mechanism.
_W163_POSIX_PATH = (
    "asserts the POSIX literal /Users/dev/..., which resolves to a drive path on Windows"
)
_W163_HOOK_COMMAND = (
    "asserts the POSIX /bin/sh hook command; Windows registers a Python command "
    "(covered by tests/harnesses/claude_native/test_claude_native_windows_hooks.py)"
)
_W163_TMUX_PANE = (
    "needs real tmux pane and raw PTY semantics; the psmux shim has no OSC status reader "
    "(Windows launch is covered by tests/terminals/test_windows_psmux.py)"
)
_W163_SESSION_RESOURCES = "tests/server/routes/test_session_resources.py::"
_W163_HOOK_FILE = "tests/harnesses/claude_native/test_claude_native_hook.py::"
_W163_REGISTRY_FILE = "tests/runner/test_resource_registry.py::"
_W163_ENTRIES = (
    *(
        (f"{_W163_SESSION_RESOURCES}{name}", _W163_POSIX_PATH)
        for name in (
            "test_offline_environment_advertises_the_same_reach_as_the_runner",
            "test_offline_environment_reach_does_not_require_server_sandbox",
            "test_offline_confined_browsing_preserves_declared_grants",
        )
    ),
    (
        "tests/server/integration/test_session_host_launch.py"
        "::test_offline_runner_serves_file_content_and_changes_from_host",
        "writes its file with write_text (CRLF on Windows) and expects LF",
    ),
    (
        "tests/cli/test_cli_auth.py::test_file_permissions",
        "needs POSIX file modes; Windows protects the token file with an ACL "
        "(covered by tests/cli/test_windows_auth_tokens.py)",
    ),
    (
        "tests/cli/test_cli_auth.py::test_token_file_path_defaults_to_home_state_dir",
        "sets only HOME; Windows expanduser reads USERPROFILE",
    ),
    *(
        (f"{_W163_HOOK_FILE}{name}", _W163_HOOK_COMMAND)
        for name in (
            "test_build_hook_settings_registers_policy_hooks_when_omnigent_server_url_set",
            "test_build_hook_settings_captures_observer_stderr",
            "test_build_hook_settings_registers_message_display_hook",
            "test_evaluate_policy_no_policy_allow_lets_installed_command_answer_in_shell",
            "test_generated_policy_command_delivers_its_verdict_through_the_fast_exit",
            "test_build_hook_settings_registers_the_route_turn_hook",
            "test_build_hook_settings_omits_the_route_turn_hook_when_routing_is_off",
        )
    ),
    *(
        (f"{_W163_REGISTRY_FILE}{name}", _W163_TMUX_PANE)
        for name in (
            "test_claude_program_status_real_launch_and_fallback",
            "test_claude_osc_error_without_a_hook_fails_the_turn_once",
            "test_claude_osc_error_is_not_failed_again_once_the_hook_lands",
        )
    ),
)
MARKER_ENTRIES = MARKER_ENTRIES + tuple(
    MarkerEntry(target, "posix_only", reason) for target, reason in _W163_ENTRIES
)
MARKER_ENTRIES = (
    *MARKER_ENTRIES,
    MarkerEntry(
        "tests/cli/test_session_create.py::"
        "test_a_session_whose_task_was_not_queued_is_still_named"
        "[202-ack0-a policy denied its message]",
        "skip",
        "deliberate on every OS: `session create` deletes the new session when a policy "
        "denies its first message, and upstream pins keeping and naming it "
        "(covered by tests/cli/test_session_create_fork.py, W-196)",
    ),
    *(
        MarkerEntry(
            f"tests/test_native_policy_hook.py::test_policy_hook_absolute_deadline[trickle-{kind}]",
            "posix_only",
            "the test server catches only BrokenPipe/ConnectionReset; a closed Windows "
            "socket raises ConnectionAbortedError, so the disconnect is never observed",
        )
        for kind in ("claude", "kimi")
    ),
)
# W-224: Windows installs Claude and Hermes with their PowerShell installers, not bash.
MARKER_ENTRIES = (
    *MARKER_ENTRIES,
    *(
        MarkerEntry(
            f"tests/onboarding/test_harness_install.py::{name}",
            "posix_only",
            "asserts the bash curl installer, which Windows replaces with the vendor "
            "PowerShell installer (covered by tests/onboarding/test_fork_harness_cli.py)",
        )
        for name in (
            "test_claude_installs_via_anthropic_native_installer",
            "test_hermes_install_spec_has_actionable_vendor_installer",
            "test_try_install_harness_cli_missing_npm",
            "test_install_harness_cli_runs_hermes_installer_then_rechecks",
        )
    ),
)


# W-435: the gateway token command is a POSIX `sh -c` string built from tmp_path; Windows
# backslashes are shell escapes, so the counter lands in the cwd. The fork refuses the
# gateway on Windows before the executor runs (tests/inner/test_copilot_gateway_windows.py).
MARKER_ENTRIES = (
    *MARKER_ENTRIES,
    *(
        MarkerEntry(
            f"tests/inner/test_copilot_executor.py::{name}",
            "posix_only",
            "POSIX sh token command with a Windows tmp_path; the fork refuses the Copilot "
            "gateway on Windows (tests/inner/test_copilot_gateway_windows.py)",
        )
        for name in (
            "test_gateway_session_uses_byok_provider_without_github_token",
            "test_gateway_token_refresh_resumes_same_session",
            "test_gateway_token_refresh_failure_fails_the_turn",
        )
    ),
)


# tests/inner: the fork drives GitHub Copilot SDK 2.x, upstream's tests SDK 1.x. These
# upstream tests expect what 2.x cannot give; test_copilot_executor_fork.py has the fork's.
_COPILOT_EXECUTOR = "tests/inner/test_copilot_executor.py::"
MARKER_ENTRIES = (
    *MARKER_ENTRIES,
    *(
        MarkerEntry(f"{_COPILOT_EXECUTOR}{name}", "skip", reason)
        for names, reason in (
            (
                (
                    "test_github_host_exported_for_bundled_cli",
                    "test_hostless_executor_clears_a_leftover_host",
                ),
                "SDK 2.x gives the CLI its own runtime env, so the fork never writes the "
                "process env",
            ),
            (
                (
                    "test_gateway_session_options_match_the_installed_sdk",
                    "test_compatible_provider_config_matches_the_installed_sdk",
                ),
                "reads SDK 1.x signatures and types, and the installed SDK is 2.x",
            ),
            (
                ("test_capabilities",),
                "a message goes into the running turn (test_fork_copilot_live_messages.py)",
            ),
        )
        for name in names
    ),
    MarkerEntry(
        "tests/inner/test_terminal.py::"
        "test_require_supported_tmux_treats_undecodable_version_as_unknown",
        "posix_only",
        "fakes tmux with a /bin/sh script, which Windows cannot run "
        "(test_terminal_fork.py has the .cmd variant)",
    ),
)


class _FakeRuntimeConnection:
    @staticmethod
    def for_spawned_stdio(**kwargs: object) -> dict[str, object]:
        return {"transport": "spawned_stdio", **kwargs}


def _client_1x_names(options: dict) -> dict:
    """The fake client's SDK 2.x *options*, plus the 1.x names upstream tests read."""
    named = {**options, "working_directory": options["runtime"]["working_directory"]}
    github = options.get("github", {})
    if "token" in github:
        named["github_token"] = github["token"]
    if "use_logged_in_user" in github:
        named["use_logged_in_user"] = github["use_logged_in_user"]
    return named


def _session_1x_names(options: dict) -> dict:
    """The same for session options; a BYOK route must also have the 2.x shape."""
    inference = options["inference"]
    named = {
        **options,
        "on_permission_request": options["permissions"]["on_request"],
        "reasoning_effort": inference["reasoning_effort"],
    }
    if "providers" in inference:
        # 2.x selects the model as ``provider/id`` and needs GitHub's own API off.
        [provider], [model] = inference["providers"], inference["models"]
        assert options["github"] == {"capi": {"enabled": False}}
        assert inference["default_provider"] == provider["name"] == model["provider"]
        assert options["model"] == f"{provider['name']}/{model['id']}"
        assert model["wire_model"] == model["id"]
        named["model"] = model["id"]
        named["provider"] = {key: value for key, value in provider.items() if key != "name"}
    return named


def _sdk2_fake_module(name: str, *, one_x_names: bool) -> types.ModuleType:
    """A module for upstream's fake ``copilot`` SDK with the surface the fork calls."""

    class _Module(types.ModuleType):
        def __setattr__(self, attribute: str, value: object) -> None:
            if one_x_names and attribute == "CopilotClient":
                value = _client_with_1x_names(value)
            super().__setattr__(attribute, value)

    module = _Module(name)
    if name == "copilot":
        module.RuntimeConnection = _FakeRuntimeConnection
    return module


def _client_with_1x_names(client: type) -> type:
    class _Client(client):
        def __init__(self, **kwargs: object) -> None:
            super().__init__(**_client_1x_names(kwargs))

        async def create_session(self, **kwargs: object) -> object:
            return await super().create_session(**_session_1x_names(kwargs))

        async def resume_session(self, session_id: str, **kwargs: object) -> object:
            return await super().resume_session(session_id, **_session_1x_names(kwargs))

    return _Client


# Imports the fake inside its body, which is after this fixture has looked for it.
_COPILOT_ALIAS_TEST = (
    "tests/runner/test_runner_dispatch.py::"
    "test_copilot_model_override_reaches_the_sdk_as_the_providers_model_id"
)


@pytest.fixture(autouse=True)
def _copilot_sdk2_surface_for_the_fake_sdk(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Give upstream's fake Copilot SDK the 2.x surface, in every test that installs it."""
    if request.node.nodeid.startswith(_COPILOT_ALIAS_TEST):
        importlib.import_module("tests.inner.test_copilot_executor")
    upstream = sys.modules.get("tests.inner.test_copilot_executor")
    if upstream is None:
        return
    module_type = functools.partial(
        _sdk2_fake_module,
        one_x_names=request.node.nodeid.startswith((_COPILOT_EXECUTOR, _COPILOT_ALIAS_TEST)),
    )
    monkeypatch.setattr(
        upstream, "types", types.SimpleNamespace(**{**vars(types), "ModuleType": module_type})
    )


_CARD_TEXT_TESTS = tuple(
    f"tests/server/integration/test_sessions_elicitation_resolve_url.py::{name}"
    for name in (
        "test_child_policy_elicitation_bubbles_to_parent_stream",
        "test_child_mcp_elicitation_bubbles_to_parent_stream",
    )
)


@pytest.fixture(autouse=True)
def _card_without_the_forks_line(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Upstream's tests compare a card's whole text: without a ceiling the fork adds no line."""
    if request.node.nodeid in _CARD_TEXT_TESTS:
        monkeypatch.setattr("omnigent.runtime.harnesses._scaffold._TURN_ABSOLUTE_TIMEOUT_S", 0.0)


def _matches(nodeid: str, target: str) -> bool:
    if "::" not in target:
        return nodeid.startswith(target + "::")
    if "[" in target:
        # A parametrized case is matched exactly, leaving its sibling cases alone.
        return nodeid == target
    # A class target covers its methods; parametrize ids are appended as ``[...]``.
    return nodeid.split("[", 1)[0] == target or nodeid.startswith(target + "::")


def _isolate_windows_profile() -> None:
    """Give isolated test runtimes their own USERPROFILE; ``Path.home()`` reads it on Windows."""
    import sys

    from tests._helpers import live_server

    original = live_server.isolated_process_env
    if getattr(original, "_sets_userprofile", False):
        return

    def isolated_process_env(*args: object, **kwargs: object) -> dict[str, str]:
        env = original(*args, **kwargs)  # type: ignore[arg-type]
        env["USERPROFILE"] = env["HOME"]
        return env

    isolated_process_env._sets_userprofile = True  # type: ignore[attr-defined]
    for module in list(sys.modules.values()):
        if getattr(module, "isolated_process_env", None) is original:
            module.isolated_process_env = isolated_process_env  # type: ignore[attr-defined]


def _harness_tmp_in_temp_dir() -> None:
    """Move the suite's harness root out of ``<drive>:\\tmp``, which ``/tmp`` means on Windows.

    ``tests/conftest.py`` creates it under ``/tmp`` for the POSIX socket-path limit; on
    Windows that is a folder at the drive root, left behind whenever a run is killed.
    """
    import sys

    conftest = sys.modules.get("tests.conftest") or sys.modules.get("conftest")
    current = getattr(conftest, "_TEST_HARNESS_TMP_PARENT", None)
    if current is None or Path(current).parent != Path(Path(current).anchor) / "tmp":
        return
    relocated = Path(tempfile.mkdtemp(prefix="omni-h-")).resolve()
    os.environ["OMNIGENT_HARNESS_TMP_PARENT"] = str(relocated)
    conftest._TEST_HARNESS_TMP_PARENT = relocated  # type: ignore[union-attr]
    shutil.rmtree(current, ignore_errors=True)


def _refuse_drive_root_tmp() -> None:
    """Make ``/tmp`` missing for tests, as it is on a clean Windows machine.

    Windows reads it as ``<drive>:\\tmp``. Tests that prefer it for short socket paths
    fall back to the temp dir when they cannot create a folder there.
    """
    import errno

    def in_root_tmp(path: object) -> bool:
        try:
            parts = Path(os.fspath(path)).parts  # type: ignore[call-overload]
        except TypeError:
            return False
        return parts[:2] == ("\\", "tmp")

    real_mkdir, real_mkdtemp = os.mkdir, tempfile.mkdtemp

    def mkdir(path: object, *args: object, **kwargs: object) -> None:
        if in_root_tmp(path):
            raise FileNotFoundError(errno.ENOENT, "no /tmp on Windows", str(path))
        real_mkdir(path, *args, **kwargs)  # type: ignore[arg-type]

    def mkdtemp(suffix: object = None, prefix: object = None, dir: object = None) -> object:
        if dir is not None and in_root_tmp(dir):
            dir = None
        return real_mkdtemp(suffix, prefix, dir)  # type: ignore[call-overload]

    os.mkdir = mkdir  # type: ignore[assignment]
    tempfile.mkdtemp = mkdtemp  # type: ignore[assignment]


def _sweep_stale_home_data_dirs(max_age_s: float = 12 * 3600) -> None:
    """Remove ``omnigent-pytest-*`` data dirs that killed runs left in the home folder.

    Only dirs untouched for ``max_age_s`` go, so a concurrent run keeps its own.
    """
    import time

    cutoff = time.time() - max_age_s
    for path in Path.home().glob("omnigent-pytest-*"):
        try:
            if path.is_dir() and not path.is_symlink() and path.stat().st_mtime < cutoff:
                shutil.rmtree(path, ignore_errors=True)
        except OSError:
            continue


_E2E_LANES = ("tests/e2e/", "tests/e2e_ui/")


def _list_every_agent_in_e2e() -> None:
    """Ask for a large ``GET /v1/agents`` page in end-to-end tests.

    The fork seeds more agents than upstream, so the default page of 20 misses some.
    """
    build = httpx.Client.build_request  # AsyncClient inherits the same function

    def build_request(client: object, *args: object, **kwargs: object) -> httpx.Request:
        request = build(client, *args, **kwargs)  # type: ignore[arg-type]
        if (
            request.method == "GET"
            and request.url.path.endswith("/v1/agents")
            and "limit" not in request.url.params
            and os.environ.get("PYTEST_CURRENT_TEST", "").startswith(_E2E_LANES)
        ):
            request.url = request.url.copy_set_param("limit", 100)
        return request

    httpx.Client.build_request = build_request  # type: ignore[method-assign]
    httpx.AsyncClient.build_request = build_request  # type: ignore[method-assign]


_list_every_agent_in_e2e()

# Upstream helpers that import pexpect or pty at module level.
_POSIX_HELPER_MODULES = frozenset(
    {
        "tests.e2e._native_resume_helpers",
        "tests.e2e.omnigent._pexpect_harness",
        "tests.e2e.omnigent._repl_test_helpers",
    }
)


class _SkipPosixHelpers(importlib.abc.MetaPathFinder):
    """Skip a test module at its import of a helper that needs a PTY and tmux."""

    def find_spec(self, fullname: str, path: object, target: object = None) -> None:
        if fullname in _POSIX_HELPER_MODULES:
            pytest.skip("POSIX-only test; requires PTY/tmux/pexpect", allow_module_level=True)


if os.name == "nt":
    sys.meta_path.insert(0, _SkipPosixHelpers())
    _isolate_windows_profile()
    _harness_tmp_in_temp_dir()
    _refuse_drive_root_tmp()
    _sweep_stale_home_data_dirs()


def pytest_unconfigure(config: pytest.Config) -> None:
    """Remove this process's Windows test data dir, which conftest puts in the home folder."""
    del config
    data_dir = os.environ.get("OMNIGENT_DATA_DIR")
    if not data_dir:
        return
    path = Path(data_dir)
    if path.parent == Path.home().resolve() and path.name.startswith("omnigent-pytest-"):
        shutil.rmtree(path, ignore_errors=True)


def _thread_timeout_on_windows(item: pytest.Item) -> None:
    """Swap a ``timeout(method="signal")`` mark for a thread timeout; Windows has no SIGALRM."""
    marker = item.get_closest_marker("timeout")
    if os.name != "nt" or marker is None or marker.kwargs.get("method") != "signal":
        return
    thread_timeout = pytest.mark.timeout(*marker.args, **{**marker.kwargs, "method": "thread"})
    # The item's own first mark is the closest one pytest-timeout reads.
    item.own_markers.insert(0, thread_timeout.mark)


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    for item in items:
        for entry in MARKER_ENTRIES:
            if _matches(item.nodeid, entry.target):
                item.add_marker(getattr(pytest.mark, entry.marker)(reason=entry.reason))
        _thread_timeout_on_windows(item)
    # Some test modules put tests/ on sys.path, where tests/deploy hides the deploy folder.
    tests_dir = str(Path(__file__).resolve().parent)
    sys.path[:] = [entry for entry in sys.path if entry != tests_dir]


# Captured at import, before any test points HOME at a fake home.
_REAL_HOME = Path.home().resolve()
_REAL_HOME_SKILL_DIRS = frozenset(
    _REAL_HOME / dotdir / "skills" for dotdir in (".agents", ".claude", ".codex")
)


@pytest.fixture(autouse=True)
def _forget_the_last_servers_stores(monkeypatch: pytest.MonkeyPatch) -> None:
    """Start without the stores of a server that an earlier test of this process built."""
    settings = sys.modules.get("omnigent._fork.central_settings.state")
    if settings is not None:
        monkeypatch.setattr(settings, "_server", None)
    picker = sys.modules.get("omnigent.server.fork_picker_agents")
    if picker is not None:
        monkeypatch.setattr(picker, "_context", None)
        monkeypatch.setattr(picker, "_app", None)
    # Not the value that is there now: the app of a module's own fixture is built before this.
    enforce = sys.modules.get("omnigent._fork.project_connection_enforce")
    if enforce is not None:
        monkeypatch.setattr(enforce, "_stores", None)
    refusal = sys.modules.get("omnigent._fork.project_connection_refusal")
    if refusal is not None:
        monkeypatch.setattr(refusal, "_connections", None)


@pytest.fixture(autouse=True)
def _hide_real_user_skills(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the developer's own skills out of discovery.

    Pytest's temp folders sit under the user profile on Windows, so the ancestor walk from
    a test workspace reaches the real ``~/.agents/skills``. Tests that set a fake home
    still see that fake home's skills.
    """
    from omnigent.spec import skill_sources

    discover = skill_sources._discover_skills

    def discover_skipping_real_home(skills_dir: Path, *args: object, **kwargs: object) -> list:
        if skills_dir.resolve() in _REAL_HOME_SKILL_DIRS:
            return []
        return discover(skills_dir, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(skill_sources, "_discover_skills", discover_skipping_real_home)

    # A Codex session start copies every skill it finds, which takes seconds for a large home.
    codex_executor = sys.modules.get("omnigent.inner.codex_executor")
    if codex_executor is None:
        return
    find = codex_executor._find_codex_skill_dirs
    monkeypatch.setattr(
        codex_executor,
        "_find_codex_skill_dirs",
        lambda source: [] if source.resolve() in _REAL_HOME_SKILL_DIRS else find(source),
    )


@pytest.fixture(autouse=True)
def _hide_host_copilot_cli_login(
    monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
) -> None:
    """Keep a developer's real `copilot login` from changing Copilot readiness verdicts."""
    monkeypatch.setenv("COPILOT_HOME", str(tmp_path_factory.mktemp("copilot-home")))


_MUX_AWARE_TESTS = ("windows", "psmux", "native_mux", "mux_program")


@pytest.fixture(autouse=True)
def _posix_mux_program_for_upstream_tests(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Upstream tests expect a literal ``tmux`` argv head; only mux-aware tests see psmux."""
    if any(part in request.node.nodeid.lower() for part in _MUX_AWARE_TESTS):
        return
    from omnigent.native import mux as native_mux

    monkeypatch.setattr(native_mux, "_HOST_MUX_IS_WINDOWS", False)
    if request.node.nodeid.startswith("tests/test_native_cost_popup.py::"):
        monkeypatch.setattr("omnigent._platform.IS_WINDOWS", False)


# Upstream tests of the exec launcher's own mechanics (env pruning, markers, hardlink and
# workspace rules). Windows refuses a launcher nobody chose, so these opt into the .cmd
# launcher; tests of that refusal are not listed.
_CMD_LAUNCHER_MECHANICS_TESTS = (
    "tests/inner/test_launcher_integrity.py::",
    "tests/inner/test_sandbox.py::test_exec_launcher_",
)


@pytest.fixture(autouse=True)
def _cmd_launcher_for_upstream_mechanics_tests(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Let upstream launcher-mechanics tests use the .cmd launcher on Windows."""
    if sys.platform != "win32":
        return
    nodeid = request.node.nodeid.replace("\\", "/")
    if any(nodeid.startswith(prefix) for prefix in _CMD_LAUNCHER_MECHANICS_TESTS):
        monkeypatch.setenv("OMNIGENT_WINDOWS_EXEC_LAUNCHER", "cmd")


# The peer-send outage grid fakes an unreachable network by patching socket.socket.connect;
# the Windows proactor loop connects through ConnectEx and never calls it.
MARKER_ENTRIES = (
    *MARKER_ENTRIES,
    *(
        MarkerEntry(
            f"tests/runner/test_session_orchestration.py::test_peer_send_outage_grid[unreachable-{persistent}-None-{outcome}]",
            "posix_only",
            "the test patches socket.socket.connect, which the Windows proactor loop bypasses",
        )
        for persistent, outcome in (("False", "queued"), ("True", "refused"))
    ),
)


def _base_nodeid(request: pytest.FixtureRequest) -> str:
    """The test's node id without its parametrize suffix, with forward slashes."""
    return request.node.nodeid.replace("\\", "/").split("[", 1)[0]


# Upstream tests that pin every server call of an automation tool. The fork first asks whether
# the session's project requires a connection (tests/test_fork_project_connection_create.py).
_AUTOMATION_CALL_TESTS = frozenset(
    f"tests/runner/test_scheduled_task_tool_dispatch.py::{name}"
    for name in (
        "test_create_posts_payload",
        "test_project_name_is_sent_as_the_resolved_project_id",
        "test_update_patches_by_id",
    )
)


@pytest.fixture(autouse=True)
def _no_connection_question_in_upstream_automation_tests(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Answer as a server without project connections, without the call that asks it."""
    if _base_nodeid(request) not in _AUTOMATION_CALL_TESTS:
        return
    from omnigent._fork import project_connection_enforce

    async def no_connections(_server_client: object) -> bool:
        return False

    monkeypatch.setattr(project_connection_enforce, "server_may_have_connections", no_connections)


_CODEX_EXECUTOR = "tests/inner/test_codex_executor.py::"
_CODEX_HOME_STAGING = f"{_CODEX_EXECUTOR}TestCodexAppServerSessionHomeStaging::"

# Upstream tests that start a Codex app server expect POSIX private-home staging.
_CODEX_SESSION_HOME_TESTS = frozenset(
    {
        f"{_CODEX_EXECUTOR}TestCodexExecutor::test_app_server_uses_workspace_cwd",
        f"{_CODEX_EXECUTOR}test_app_server_negotiates_direct_tools_from_server_version",
        f"{_CODEX_EXECUTOR}test_app_server_start_uses_real_home_for_private_inherited_codex_home",
        f"{_CODEX_EXECUTOR}test_app_server_start_preserves_custom_home_from_inherited_private_symlink",
        f"{_CODEX_HOME_STAGING}test_start_stages_empty_skills_before_worker_spawn_when_disabled",
        f"{_CODEX_HOME_STAGING}test_start_copies_skills_into_the_home_when_no_link_is_possible",
    }
)

# Upstream tests that create real symlinks, which a Windows account may not be allowed to.
_CODEX_SYMLINK_TESTS = frozenset(
    f"{_CODEX_EXECUTOR}{name}"
    for name in (
        "test_populate_codex_skills_copy_mode_keeps_skill_symlinks_as_links",
        "test_populate_codex_skills_copy_mode_never_materializes_linked_skills",
        "test_populate_codex_home_config_symlinks_auth_and_config",
        "test_populate_codex_home_config_hard_links_remote_mcp_oauth",
        "test_populate_codex_home_config_replaces_legacy_credentials_symlink",
        "test_populate_codex_home_config_symlinks_memories",
        "test_populate_codex_home_config_symlinks_plugins_cache",
        "test_populate_codex_home_config_symlinks_hooks_json",
        "test_app_server_start_preserves_custom_home_from_inherited_private_symlink",
    )
)

# The signer lifecycle tests stage a Codex home too, and their fake signer answers with
# /private paths, which Windows calls relative.
_SIGNER_LIFECYCLE = "tests/inner/test_model_signer_lifecycle.py::"
_FAKE_SIGNER_USERS = (
    _SIGNER_LIFECYCLE,
    "tests/inner/test_model_signer_lifecycle_fork.py::",
    "tests/inner/test_codex_executor.py::",
    "tests/inner/test_codex_executor_windows.py::",
)
_CODEX_SESSION_HOME_TESTS |= {
    f"{_SIGNER_LIFECYCLE}{name}"
    for name in (
        "test_signer_preflights_before_codex_state_and_worker_spawn",
        "test_required_catalog_failure_stops_before_worker_preparation",
        "test_signer_exit_before_worker_spawn_fails_startup",
        "test_signer_exit_during_worker_spawn_tears_worker_down",
        "test_signer_backed_home_excludes_host_credential_files",
        "test_failure_after_signer_readiness_closes_signer_and_state",
        "test_retry_uses_a_fresh_signer_after_failed_preflight",
        "test_signer_exit_terminates_worker",
        "test_signer_exit_escalates_to_kill_for_term_ignoring_worker",
        "test_runner_close_terminates_worker_without_waiting_for_signer",
        "test_cancelled_close_contains_worker_and_retains_incomplete_signer_cleanup",
        "test_cancelled_start_reclaims_worker_prepared_in_background_thread",
        "test_concurrent_close_during_spawn_reaps_returned_worker",
    )
}


@pytest.fixture(autouse=True)
def _signer_paths_have_a_drive(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Root the upstream fake signer's paths on the current drive, for every file that uses it."""
    if os.name == "posix" or not _base_nodeid(request).startswith(_FAKE_SIGNER_USERS):
        return
    from tests.inner import test_model_signer_lifecycle

    anchor = Path.cwd().anchor
    monkeypatch.setattr(test_model_signer_lifecycle, "Path", lambda *parts: Path(anchor, *parts))


# The hooks generation tests stage a Codex home too, and several expect real symlinks.
_CODEX_HOOKS = "tests/inner/test_codex_hooks_generation.py::"
_CODEX_SESSION_HOME_TESTS |= {
    f"{_CODEX_HOOKS}{name}"
    for name in (
        "test_app_server_argv_carries_no_hook_trust_flag",
        "test_app_server_keeps_symlinked_hooks_when_routing_off",
        "test_a_plain_codex_session_gets_no_probe_and_keeps_its_hooks_symlink",
        "test_a_pinned_smart_routing_codex_session_gets_the_catalog_only",
        "test_an_auto_harness_codex_session_gets_the_catalog_and_the_spawn_gate",
        "test_an_old_codex_cli_registers_no_spawn_gate",
        "test_a_new_enough_codex_cli_registers_the_spawn_gate",
        "test_an_old_codex_cli_keeps_the_sdk_harness_hooks_symlinked",
    )
}
_CODEX_SYMLINK_TESTS |= {
    f"{_CODEX_HOOKS}{name}"
    for name in (
        "test_write_router_hooks_file_replaces_symlink_and_merges",
        "test_populate_skips_hooks_symlink_when_hooks_are_injected",
        "test_populate_symlinks_hooks_when_none_are_injected",
        "test_app_server_keeps_symlinked_hooks_when_routing_off",
        "test_a_plain_codex_session_gets_no_probe_and_keeps_its_hooks_symlink",
        "test_a_pinned_smart_routing_codex_session_gets_the_catalog_only",
        "test_an_old_codex_cli_registers_no_spawn_gate",
        "test_an_old_codex_cli_keeps_the_sdk_harness_hooks_symlinked",
    )
}
MARKER_ENTRIES = (
    *MARKER_ENTRIES,
    MarkerEntry(
        f"{_CODEX_HOOKS}test_router_hooks_settings_registers_the_pretooluse_gate",
        "posix_only",
        "expects the bridge path unquoted and with the OS separator; the Windows hook command "
        "quotes a forward-slash path (test_router_hooks_windows.py)",
    ),
)

# tests/inner attachments: Windows stores them behind private ACLs, under its own default root.
_ATTACHMENTS = "tests/inner/test_native_attachments.py::"
_CODEX_SYMLINK_TESTS |= {
    f"{_ATTACHMENTS}{name}"
    for name in (
        "test_materialize_cache_refuses_symlinked_destination",
        "test_materialize_cache_refuses_symlinked_attachments_dir",
    )
}
MARKER_ENTRIES = (
    *MARKER_ENTRIES,
    MarkerEntry(
        f"{_ATTACHMENTS}test_resize_alias_copy_failure_leaves_no_partial_cache",
        "posix_only",
        "fails the copy through shutil.copyfile; Windows writes through a file handle "
        "(test_windows_attachments.py has that variant)",
    ),
    MarkerEntry(
        f"{_ATTACHMENTS}test_attachment_cache_defaults_to_omnigent_folder",
        "posix_only",
        "Windows keeps the default cache under LOCALAPPDATA (test_windows_attachments.py)",
    ),
)


@pytest.fixture(autouse=True)
def _private_tmp_path_for_attachment_tests(request: pytest.FixtureRequest) -> Iterator[None]:
    """Give the upstream attachment tests a directory without inherited ACL grants."""
    if (
        os.name != "nt"
        or not _base_nodeid(request).startswith(_ATTACHMENTS)
        or "tmp_path" not in request.fixturenames
    ):
        yield
        return
    from tests._helpers.private_directory import private_directory

    with private_directory() as path:
        # Set before pytest fills the test's arguments, which then keeps this value.
        request.node.funcargs["tmp_path"] = path
        cwd = os.getcwd()
        yield
        # A test may still be inside the directory; Windows cannot remove it then.
        os.chdir(cwd)


# tests/inner copy-on-write: the upstream tests drive the Linux backend with fakes, which also
# need the parts of ``os`` that only Linux has.
_COPY_ON_WRITE = "tests/inner/test_copy_on_write.py::"
_CODEX_SYMLINK_TESTS |= {f"{_COPY_ON_WRITE}test_resolved_alias_conflict_is_rejected"}


class _PosixOsView:
    """``os`` as the bwrap backend sees it on Linux."""

    name = "posix"

    def __getattr__(self, attribute: str) -> object:
        return getattr(os, attribute)


class _LinuxKeeperOsView(_PosixOsView):
    """Plus a kernel release and namespace inodes for the faked mount keeper."""

    def uname(self) -> types.SimpleNamespace:
        return types.SimpleNamespace(release="6.8.0")

    def stat(self, path: object, *args: object, **kwargs: object) -> object:
        if str(path).startswith("/proc/") and "/ns/" in str(path):
            return types.SimpleNamespace(st_ino=456)
        return os.stat(path, *args, **kwargs)


@pytest.fixture(autouse=True)
def _linux_os_for_copy_on_write_tests(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Show the sandbox modules a Linux ``os`` while these tests run on Windows."""
    if sys.platform != "win32" or not _base_nodeid(request).startswith(_COPY_ON_WRITE):
        return
    monkeypatch.setattr("omnigent.inner.bwrap_sandbox.os", _PosixOsView())
    monkeypatch.setattr("omnigent.sandbox.copy_on_write.os", _LinuxKeeperOsView())


# tests/inner git SSH: the broker needs a Unix sandbox backend, and its identity files are POSIX
# host paths, which the parser tests build from tmp_path.
_GIT_SSH = "tests/inner/test_git_ssh.py::"
_GIT_SSH_PARSER_TESTS = frozenset(
    f"{_GIT_SSH}{name}"
    for name in (
        "test_git_ssh_parser_accepts_exact_dns_binding",
        "test_git_ssh_parser_rejects_unsafe_binding",
        "test_git_ssh_loopback_requires_exact_local_grant",
    )
)
MARKER_ENTRIES = (
    *MARKER_ENTRIES,
    *(
        MarkerEntry(f"{_GIT_SSH}{name}", "posix_only", "needs the Unix Git SSH broker")
        for name in (
            "test_git_ssh_transfer_limit_reports_denial",
            "test_git_ssh_broker_fetch_and_denials",
            "test_git_ssh_broker_push_requires_write_binding",
            "test_git_ssh_broker_uses_dns_name_and_pinned_address",
            "test_git_ssh_broker_rejects_wrong_host_key",
            "test_git_ssh_revocation_terminates_active_connection",
            "test_git_ssh_socket_requires_its_own_capability",
            "test_git_ssh_stop_closes_idle_handshake",
            "test_git_ssh_stop_revokes_socket_during_stalled_dns",
        )
    ),
    MarkerEntry(
        f"{_GIT_SSH}test_git_ssh_empty_programmatic_bindings_fail_loudly",
        "posix_only",
        "Windows refuses the broker before it looks at the bindings (test_git_ssh_fork.py)",
    ),
)


@pytest.fixture(autouse=True)
def _posix_identity_paths_for_git_ssh_parser_tests(request: pytest.FixtureRequest) -> None:
    """Build the upstream parser tests' credential paths as POSIX paths on Windows."""
    if os.name != "nt" or _base_nodeid(request) not in _GIT_SSH_PARSER_TESTS:
        return
    # Set before pytest fills the test's arguments, which then keeps this value.
    request.node.funcargs["tmp_path"] = PurePosixPath("/sandbox")


# tests/inner Pi settings: Windows link targets carry an extended-length prefix, and a rooted
# settings path gets the agent directory's drive (test_pi_settings_fork.py).
_PI_SETTINGS = "tests/inner/test_pi_settings.py::"
_PI_READLINK_TESTS = frozenset(
    f"{_PI_SETTINGS}test_prepare_managed_pi_agent_dir_{name}"
    for name in (
        "links_only_supported_resources",
        "replaces_stale_links_on_reuse",
        "keeps_links_resolving_to_the_source",
    )
)
MARKER_ENTRIES = (
    *MARKER_ENTRIES,
    *(
        MarkerEntry(
            f"{_PI_SETTINGS}{name}",
            "posix_only",
            "expects a rooted settings path unchanged; Windows adds the drive",
        )
        for name in (
            "test_prepare_managed_pi_agent_dir_copies_settings_and_symlinks_npm",
            "test_relative_settings_keep_their_original_root",
        )
    ),
)


@pytest.fixture(autouse=True)
def _plain_link_targets_for_pi_settings_tests(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Read links back without the ``\\\\?\\`` prefix Windows stores on them."""
    if os.name != "nt" or _base_nodeid(request) not in _PI_READLINK_TESTS:
        return
    readlink = Path.readlink
    monkeypatch.setattr(
        Path, "readlink", lambda self: Path(str(readlink(self)).removeprefix("\\\\?\\"))
    )


MARKER_ENTRIES = (
    *MARKER_ENTRIES,
    MarkerEntry(
        "tests/runtime/harnesses/test_runner.py::"
        "test_main_freezes_gc_and_arms_first_turn_freeze_before_serving",
        "posix_only",
        "its fake server has no handle_exit for the Windows Ctrl-Break handler "
        "(test_runner_fork.py)",
    ),
)


# tests/inner: upstream tests that create symlinks skip where the account may not, at the call
# that needs the privilege, so their other parameter cases still run.
_SYMLINK_OR_SKIP_TESTS = frozenset(
    f"tests/inner/{name}"
    for name in (
        "test_credential_refresh.py::test_refresh_requires_a_policy_and_revalidates_rotation",
        "test_credential_refresh.py::test_rejects_sandbox_writable_refresh_sources",
        "test_credential_refresh.py::test_rejects_sandbox_readable_refresh_sources",
        "test_credential_refresh.py::test_refresh_rejects_changed_private_symlink_target",
        "test_os_env_grant_reach.py::test_symlink_inside_grant_cannot_escape_grant",
        "test_os_env_grant_reach.py::test_contained_realpath_decides_on_the_symlink_target",
        "test_os_env_grant_reach.py::"
        "test_contained_realpath_admits_a_symlink_loop_but_it_reaches_nothing",
    )
)


@pytest.fixture(autouse=True)
def _skip_at_the_symlink_call_without_privilege(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Turn Windows error 1314 from ``Path.symlink_to`` into a skip."""
    if sys.platform != "win32" or _base_nodeid(request) not in _SYMLINK_OR_SKIP_TESTS:
        return
    symlink_to = Path.symlink_to

    def symlink_or_skip(link: Path, target: str | Path, target_is_directory: bool = False) -> None:
        try:
            # Windows needs the directory flag the POSIX-written calls leave out.
            symlink_to(link, target, target_is_directory or (link.parent / target).is_dir())
        except OSError as exc:
            if getattr(exc, "winerror", None) != 1314:
                raise
            pytest.skip("Windows account lacks symlink privilege (WinError 1314)")

    monkeypatch.setattr(Path, "symlink_to", symlink_or_skip)


MARKER_ENTRIES = (
    *MARKER_ENTRIES,
    MarkerEntry(
        "tests/inner/test_os_env_grant_reach.py::"
        "test_containment_prefix_appends_exactly_one_separator",
        "posix_only",
        "expects the rooted path /data unchanged; Windows adds the drive "
        "(test_os_env_grant_reach_fork.py)",
    ),
)


# tests/inner ACP executor: test_acp_executor_windows.py has the fork's versions of these.
_ACP_EXECUTOR = "tests/inner/test_acp_executor.py::"
MARKER_ENTRIES = (
    *MARKER_ENTRIES,
    *(
        MarkerEntry(
            f"{_ACP_EXECUTOR}{name}",
            "skip",
            "deliberate on every OS: the fork fails a turn whose picked model the agent "
            "refuses, and only an optional default is dropped quietly",
        )
        for name in (
            "test_model_override_skipped_when_agent_has_no_model_option",
            "test_model_override_rejection_latches_off_and_does_not_raise",
            "test_model_override_trusts_echoed_value_over_request",
            "test_set_model_rejection_latches_off_and_does_not_raise",
        )
    ),
    MarkerEntry(
        f"{_ACP_EXECUTOR}test_start_process_guard_raises_clear_error_on_deleted_cwd",
        "posix_only",
        "looks for str(path) in a message that quotes it with repr, which doubles Windows "
        "backslashes",
    ),
    *(
        MarkerEntry(
            f"{_ACP_EXECUTOR}{name}",
            "posix_only",
            "expects /etc/... unchanged; Windows resolves it on the working drive "
            "(test_acp_executor_windows.py)",
        )
        for name in (
            "test_location_and_diff_content_targets_are_collected",
            "test_move_destination_is_policy_checked",
            "test_changes_map_move_destinations_are_checked",
            "test_apply_patch_markers_are_policy_checked",
            "test_content_diff_blocks_are_targets",
            "test_rename_only_diffs_are_targets",
            "test_copy_and_diff_git_headers_are_targets",
            "test_absolute_read_target_is_checked_like_any_path",
            "test_bare_request_resolves_locations_from_the_announcement",
            "test_request_and_announcement_targets_never_erase_each_other",
            "test_repeated_announcements_do_not_duplicate_cached_targets",
        )
    ),
    MarkerEntry(
        "tests/inner/test_proc_and_platform.py::"
        "test_cli_fallback_dirs_skip_drive_root_dirs_on_windows[True]",
        "posix_only",
        "Windows also probes the user's %APPDATA% and %LOCALAPPDATA% install folders "
        "(tests/onboarding/test_fork_harness_cli.py)",
    ),
)


_DATABRICKS_EXECUTOR = "tests/inner/test_databricks_executor.py::"

# Upstream tests that need the Databricks SDK, which the fork does not require everywhere.
_DATABRICKS_SDK_TESTS = frozenset(
    f"{_DATABRICKS_EXECUTOR}{name}"
    for name in (
        "test_databricks_gateway_host_missing_profile_falls_back_to_ambient",
        "test_read_databrickscfg_falls_back_when_sdk_raises",
        "test_read_databrickscfg_missing_profile_uses_ambient_credentials",
        "test_read_databrickscfg_missing_profile_ambient_also_fails_uses_file_fallback",
        "test_read_databrickscfg_missing_profile_service_principal_via_ambient",
        "test_read_databrickscfg_oauth_profile_returns_fresh_bearer",
        "test_resolve_databricks_auth_returns_bearer_auth_and_host",
        "test_resolve_databricks_auth_invalid_profile_raises_clear_error",
        "test_resolve_databricks_auth_env_profile_falls_back_to_ambient_with_warning",
        "test_resolve_databricks_auth_explicit_profile_not_found_raises",
        "test_resolve_auth_for_host_prefers_matching_profile",
        "test_resolve_auth_for_host_uses_profile_cli_when_sdk_is_ambiguous",
        "test_resolve_auth_for_host_falls_back_to_cli_when_no_profile_matches",
        "test_resolve_auth_for_host_prefers_user_over_gcp_service_account_first_in_file",
        "test_resolve_auth_for_host_env_profile_selects_sp_over_valid_user",
        "test_resolve_auth_for_host_selects_user_token_over_sp_token",
        "test_resolve_auth_for_host_warns_when_stale_user_falls_through_to_sp",
        "test_no_ambient_databricks_source_skips_the_sdk",
        "test_a_databricks_config_file_alone_consults_the_sdk",
        "test_model_serving_environment_alone_consults_the_sdk",
    )
) | frozenset(
    f"tests/inner/test_databricks_auth_command.py::{name}"
    for name in (
        "test_the_sdk_entrypoint_prints_the_resolved_bearer",
        "test_profile_pinning_scrubs_the_ambient_credential_env_vars",
        "test_the_sdk_path_bounds_and_restores_the_network_timeout",
    )
)


def _symlink_privilege_is_missing(directory: Path) -> bool:
    """Probe for the Windows symlink privilege (WinError 1314) in ``directory``."""
    source = directory / "symlink-probe-source"
    source.write_text("probe")
    try:
        (directory / "symlink-probe-link").symlink_to(source)
    except OSError as exc:
        if getattr(exc, "winerror", None) == 1314:
            return True
        raise
    return False


@pytest.fixture
def mock_codex_session_home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Isolate transport/lifecycle tests from the POSIX private-home contract."""
    from omnigent.inner import codex_executor

    # Windows modes never read 0o700 and its temp root has no sticky bit, so signer
    # sessions would be refused; stage under tmp_path and report the private mode.
    private_stat = types.SimpleNamespace(
        **{name: getattr(codex_executor.stat, name) for name in dir(codex_executor.stat)},
    )
    private_stat.S_IMODE = lambda _mode: 0o700
    private_stat.S_IWGRP = private_stat.S_IWOTH = 0
    monkeypatch.setattr(codex_executor, "stat", private_stat)
    monkeypatch.setattr(codex_executor, "codex_home_staging_root", lambda: tmp_path)


@pytest.fixture(autouse=True)
def _codex_session_home_for_upstream_tests(request: pytest.FixtureRequest) -> None:
    """Stage the Codex session home outside the POSIX private-home contract off POSIX."""
    if os.name != "posix" and _base_nodeid(request) in _CODEX_SESSION_HOME_TESTS:
        request.getfixturevalue("mock_codex_session_home")


@pytest.fixture(autouse=True)
def _codex_symlink_privilege_for_upstream_tests(
    request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory
) -> None:
    """Skip upstream Codex tests that create real symlinks without the Windows privilege."""
    if sys.platform != "win32" or _base_nodeid(request) not in _CODEX_SYMLINK_TESTS:
        return
    if _symlink_privilege_is_missing(tmp_path_factory.mktemp("symlink-probe")):
        pytest.skip("Windows account lacks symlink privilege (WinError 1314)")


@pytest.fixture(autouse=True)
def _databricks_sdk_for_upstream_tests(request: pytest.FixtureRequest) -> None:
    """Skip upstream Databricks tests that call the SDK when it is not installed."""
    if _base_nodeid(request) not in _DATABRICKS_SDK_TESTS:
        return
    try:
        import databricks.sdk.config  # noqa: F401
    except ImportError:
        pytest.skip("databricks-sdk not installed")


_PTY_TMUX_PEXPECT = "requires PTY/tmux/pexpect"

# Upstream test files that need a PTY, tmux or pexpect; Windows does not collect them.
_POSIX_ONLY_MODULES = (
    "tests/e2e/omnigent/test_host_ctrl_c_stop_server.py",
    "tests/e2e/omnigent/test_repl_overview_subagent_visibility.py",
    "tests/e2e/omnigent/test_repl_overview_terminal_visibility.py",
    "tests/e2e/omnigent/test_repl_session_lifecycle.py",
    "tests/e2e/omnigent/test_run_omnigent_coding_supervisor.py",
    "tests/e2e/omnigent/test_run_omnigent_sessions_default.py",
    "tests/frontends/sdk/test_ctrl_c.py",
    "tests/frontends/sdk/test_double_render.py",
    "tests/frontends/sdk/test_overflow_render.py",
    "tests/frontends/sdk/test_overlay_refresh.py",
    "tests/frontends/sdk/test_overlay_search.py",
    "tests/frontends/sdk/test_overlay_tab_refresh.py",
    "tests/frontends/sdk/test_prompt_expansion.py",
    # These import test_host_ctrl_c_stop_server, so they skipped with it before.
    "tests/e2e/omnigent/test_host_daemon_gcloud_adc_env_e2e.py",
    "tests/e2e/omnigent/test_host_daemon_lifecycle_lock_e2e.py",
    "tests/e2e/omnigent/test_host_daemon_telemetry_env_e2e.py",
    "tests/e2e/omnigent/test_host_no_open.py",
    "tests/e2e/omnigent/test_host_stop_dead_server.py",
)

MARKER_ENTRIES = (
    *MARKER_ENTRIES,
    *(MarkerEntry(path, "posix_only", _PTY_TMUX_PEXPECT) for path in _POSIX_ONLY_MODULES),
)


def pytest_ignore_collect(collection_path: Path, config: pytest.Config) -> bool | None:
    """Skip collecting the PTY-only test files on Windows, where they cannot import."""
    if sys.platform != "win32":
        return None
    try:
        relative = collection_path.relative_to(config.rootpath).as_posix()
    except ValueError:
        return None
    skipped = relative in _POSIX_ONLY_MODULES or relative in _WINDOWS_COLLECTION_ERRORS
    return True if skipped else None


# Windows bundles local agent configs through a fork leaf instead of refusing.
MARKER_ENTRIES = (
    *MARKER_ENTRIES,
    MarkerEntry(
        "tests/runner/test_runner_dispatch.py::"
        "test_local_agent_bundle_refuses_unsupported_platform",
        "posix_only",
        "Windows walks agent configs without dir_fd "
        "(tests/runner/test_windows_agent_bundle_fork.py)",
    ),
)


# Windows test triage: upstream tests that assume POSIX paths, mode bits, quoting or tools.
_POSIX_PATH_LITERALS = (
    "asserts POSIX path literals; Windows paths use backslashes and drive letters"
)
_HOME_ONLY = "sets only HOME; Windows expanduser reads USERPROFILE"
_MODE_BITS = "asserts POSIX owner-only mode bits, which Windows does not report"
_TOML_BACKSLASH = "writes the Windows CLI path unescaped into a TOML basic string"
_PI = "tests/harnesses/pi_native/"
_PI_CREDENTIALS = f"{_PI}test_pi_native_credentials.py::"

# Module files that cannot be collected on Windows without a UTF-8 locale.
_WINDOWS_COLLECTION_ERRORS = (
    "tests/scripts/test_open_code_review_workflow.py",
    "tests/inner/egress/test_build_tool_download.py",
)

MARKER_ENTRIES = (
    *MARKER_ENTRIES,
    MarkerEntry(
        _WINDOWS_COLLECTION_ERRORS[0],
        "posix_only",
        "reads a UTF-8 workflow file with the locale encoding at import (fails collection "
        "without PYTHONUTF8) and runs bash scripts that need a POSIX bash and jq",
    ),
    *(
        MarkerEntry(f"tests/repl/test_tmux_pane.py::{name}", "posix_only", _POSIX_PATH_LITERALS)
        for name in (
            "test_resolve_argv_uses_abspath_when_argv0_is_path_shaped",
            "test_resolve_argv_uses_which_when_argv0_is_bare_name",
            "test_register_pane_advertises_options_and_wraps_bindings",
        )
    ),
    *(
        MarkerEntry(f"{_PI}test_pi_native_bridge.py::{name}", "posix_only", _MODE_BITS)
        for name in (
            "test_write_agent_instructions_replaces_symlink_and_clears_stale_text",
            "test_prepare_bridge_dir_is_owner_only",
        )
    ),
    MarkerEntry(
        f"{_PI_CREDENTIALS}test_write_models_config_is_owner_only", "posix_only", _MODE_BITS
    ),
    MarkerEntry(
        f"{_PI_CREDENTIALS}test_run_auth_command_timeout_kills_the_helper",
        "posix_only",
        "quotes the helper command with shlex for a POSIX shell; Windows runs it through cmd",
    ),
    *(
        MarkerEntry(f"{_PI_CREDENTIALS}{name}", "posix_only", _HOME_ONLY)
        for name in (
            "test_cli_config_databricks_resolves_to_anthropic_gateway",
            "test_cli_config_databricks_respects_model_override",
            "test_real_gateway_still_resolves_after_hardening",
            "test_cli_config_preserves_auth_refresh_settings",
            "test_cli_config_databricks_as_sole_default_selected_for_pi",
            "test_explicit_pi_pin_selects_cli_config_databricks_over_anthropic_key",
            "test_cli_config_databricks_registers_gpt_provider",
            "test_cli_config_pi_provider_uses_live_discovery_over_catalog_default",
            "test_cli_config_pi_provider_explicit_override_wins_over_discovery",
            "test_cli_config_pi_provider_discovery_failure_falls_back_to_catalog_default",
        )
    ),
    MarkerEntry(
        f"{_PI}test_pi_native_extension.py::test_text_deltas_post_incrementally_with_stable_id",
        "posix_only",
        "hands node a /tmp config path that does not exist on Windows",
    ),
    MarkerEntry(
        f"{_PI}test_pi_native_resume.py::test_records_header_first_and_well_formed",
        "posix_only",
        _POSIX_PATH_LITERALS,
    ),
    *(
        MarkerEntry(f"tests/runner/test_runner_entry.py::{name}", "posix_only", reason)
        for name, reason in (
            (
                "test_host_interactive_shells_from_env_normalizes_inventory",
                "lists the zsh shell, which Windows does not have",
            ),
            (
                "test_apply_host_interactive_shells_only_replaces_native_wrappers",
                "lists the zsh shell, which Windows does not have",
            ),
            (
                "test_apply_host_sandbox_grants_extends_every_declared_sandbox",
                "grants /srv paths, which are not absolute on Windows",
            ),
            (
                "test_apply_host_sandbox_grants_leaves_unlisted_grant_kind_unset",
                "grants /srv paths, which are not absolute on Windows",
            ),
            (
                "test_load_runner_sandbox_grants_reads_absolute_paths",
                "grants /srv paths, which are not absolute on Windows",
            ),
            (
                "test_resolve_agent_spec_from_server_applies_host_sandbox_grants",
                "grants /srv paths, which are not absolute on Windows",
            ),
        )
    ),
    *(
        MarkerEntry(
            f"tests/git_providers/test_code_host_instances.py::{name}",
            "posix_only",
            _TOML_BACKSLASH,
        )
        for name in (
            "test_an_instance_loads_with_its_resolved_command_and_ceiling",
            "test_instances_are_found_by_provider_and_host",
            "test_instances_cannot_share_an_id_or_a_host",
            "test_instance_records_cannot_change_after_loading",
            "test_arguments_stay_literal_with_no_shell",
            "test_one_broken_instance_refuses_every_instance",
            "test_ordinary_code_gets_instance_records_only_from_the_loader",
            "test_a_broken_rule_refuses_the_file",
        )
    ),
    *(
        MarkerEntry(
            target,
            "skip",
            "the fork's patch hook imports omnigent._fork in every interpreter on every OS, so "
            "the subprocess import list is not stdlib-only",
        )
        for target in (
            "tests/git_providers/test_stdlib_imports.py::test_descriptors_import_only_the_standard_library",
            "tests/git_providers/test_code_host_instances.py::"
            "test_the_instance_modules_import_only_the_standard_library",
        )
    ),
    MarkerEntry(
        "tests/git_providers/test_github_descriptor.py::"
        "test_a_cached_hosts_file_does_not_answer_for_another_config_dir",
        "posix_only",
        "fakes os.name as posix, which Windows path handling ignores",
    ),
    MarkerEntry(
        _WINDOWS_COLLECTION_ERRORS[1],
        "posix_only",
        "imports fcntl at module level (upstream test for the sandbox build-tool download); "
        "the product code is portable",
    ),
)


_AMBIENT_RUNNER_ENV = ("OMNIGENT_SERVER_AZURE_DEVOPS_SERVER",)


def scrub_ambient_runner_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Drop values a runner stamps into its children, as a test run inside one inherits them."""
    for name in _AMBIENT_RUNNER_ENV:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(autouse=True)
def _no_ambient_runner_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep a developer's own Omnigent runner session from changing test outcomes."""
    scrub_ambient_runner_env(monkeypatch)


# The shell-script tests of the merge gate run bare ``bash`` and need ``jq``. On Windows bare
# ``bash`` is the WSL launcher unless Git Bash is first on PATH, and jq is rarely installed.
_POSIX_SHELL_GATE_TESTS = frozenset(
    f"tests/scripts/test_dependency_ci.py::{name}"
    for name in (
        "test_changed_npm_peer_gate_uses_candidate_lock_and_npm_semver",
        "test_configured_container_manifests_have_consumer_coverage",
        "test_matrix_skip_output_matches_job_guard",
        "test_merge_diff_selects_union_and_drives_existing_matrices",
        "test_merge_gate_ages_selected_check_suite_not_newest_workflow",
        "test_merge_gate_blocks_each_failed_eight_shard_check",
        "test_merge_gate_does_not_expire_dco_or_intentionally_skipped_checks",
        "test_merge_gate_emits_freshness_failure_when_api_read_fails",
        "test_merge_gate_expires_original_workflow_after_24_hours",
        "test_merge_gate_expiry_includes_workflows_vouching_for_absent_checks",
        "test_merge_gate_fails_closed_without_valid_workflow_provenance",
        "test_merge_gate_follows_the_newest_workflow_run_when_rereading",
        "test_merge_gate_reports_red_after_the_lag_rereads_run_out",
        "test_merge_gate_reports_red_without_rereading_when_a_red_check_is_not_lagging",
        "test_merge_gate_requires_successful_workflow_for_empty_integration",
        "test_merge_gate_rereads_a_check_that_lags_its_completed_workflow",
        "test_merge_gate_skip_membership_with_a_large_check_list",
        "test_merge_gate_stale_workflow_cannot_vouch_for_absent_checks",
        "test_merge_gate_waits_for_selected_rust_checks",
        "test_ui_snapshot_detect_renders_web_dependency_bumps",
        "test_workflows_connect_selection_to_jobs",
    )
)


@functools.cache
def posix_shell_gate_toolchain_missing() -> bool:
    """Whether bare ``bash`` fails to pass its environment on, or ``jq`` is not on PATH."""
    if shutil.which("jq") is None:
        return True
    try:
        probe = subprocess.run(
            ["bash", "-c", 'test "$FORK_BASH_PROBE" = 1'],
            env={**os.environ, "FORK_BASH_PROBE": "1"},
            capture_output=True,
            timeout=60,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return True
    return probe.returncode != 0


@pytest.fixture(autouse=True)
def _posix_shell_toolchain_for_merge_gate_tests(request: pytest.FixtureRequest) -> None:
    """Skip the merge-gate shell tests where the host has no usable bash and jq."""
    if sys.platform != "win32" or _base_nodeid(request) not in _POSIX_SHELL_GATE_TESTS:
        return
    if posix_shell_gate_toolchain_missing():
        pytest.skip("needs a POSIX bash that passes its environment on (Git Bash) and jq on PATH")


_GIT_BASH_TESTS = frozenset(
    {
        "tests/harnesses/claude_native/test_claude_native_bridge.py::"
        "test_statusline_shell_command_captures_and_chains",
    }
)


@functools.cache
def git_bash_missing() -> bool:
    """Whether Claude's Git Bash consumer cannot be located the way the status line finds it."""
    from omnigent.harnesses.claude_native.windows_hooks import status_shell_command

    try:
        status_shell_command("true")
    except FileNotFoundError:
        return True
    return False


@pytest.fixture(autouse=True)
def _git_bash_for_status_line_chain_tests(request: pytest.FixtureRequest) -> None:
    """Skip the status-line chaining test where the host exposes no Git Bash."""
    if sys.platform != "win32" or _base_nodeid(request) not in _GIT_BASH_TESTS:
        return
    if git_bash_missing():
        pytest.skip("chains the status line through Git Bash, which this host does not expose")


_RECOVERY_HINT_FLOOR_S = 0.5
_RECOVERY_HINT_TIMEOUT_TESTS = frozenset(
    {
        "tests/server/scheduled/test_claimed_fire.py::"
        "test_sandbox_that_never_registers_is_abandoned_and_torn_down",
    }
)


@pytest.fixture(autouse=True)
def _recovery_hint_timeout_covers_a_windows_thread_start(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Keep a test's 10 ms recovery-hint wait from expiring before a Windows thread starts."""
    if sys.platform != "win32" or _base_nodeid(request) not in _RECOVERY_HINT_TIMEOUT_TESTS:
        return
    from omnigent.server import managed_hosts

    read_hint = managed_hosts.read_provider_recovery_hint

    async def read_with_floor(hint):
        current = managed_hosts.PROVIDER_RECOVERY_HINT_TIMEOUT_S
        monkeypatch.setattr(
            managed_hosts,
            "PROVIDER_RECOVERY_HINT_TIMEOUT_S",
            max(current, _RECOVERY_HINT_FLOOR_S),
        )
        return await read_hint(hint)

    # fire imports the reader by name, so it needs its own patch.
    from omnigent.server.scheduled import fire

    monkeypatch.setattr(managed_hosts, "read_provider_recovery_hint", read_with_floor)
    monkeypatch.setattr(fire, "read_provider_recovery_hint", read_with_floor)


_FORWARDER_SETTLE_FLOOR_S = 3.0
_FORWARDER_SETTLE_TESTS = frozenset(
    {
        "tests/harnesses/claude_native/forwarder/test_diagnostics.py::"
        "test_unusable_transcript_keeps_the_saved_checkpoint",
    }
)


@pytest.fixture(autouse=True)
def _forwarder_settle_wait_covers_a_loaded_windows_runner(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Give the forwarder's first checkpoint longer than a fixed 0.3 s settle on Windows CI."""
    if sys.platform != "win32" or _base_nodeid(request) not in _FORWARDER_SETTLE_TESTS:
        return
    real_sleep = asyncio.sleep

    async def sleep_with_floor(delay, *args, **kwargs):
        # Only the helper's settle wait (0.3 s) is lengthened; poll waits stay short.
        if delay == 0.3:
            delay = _FORWARDER_SETTLE_FLOOR_S
        return await real_sleep(delay, *args, **kwargs)

    _replace_module_sleep(monkeypatch, request.module, sleep_with_floor)


def _replace_module_sleep(monkeypatch: pytest.MonkeyPatch, module, sleep) -> None:
    """Give one test module its own ``asyncio.sleep``; the code under test keeps the real one."""
    shim = types.SimpleNamespace(
        **{name: getattr(asyncio, name) for name in dir(asyncio) if not name.startswith("__")}
    )
    shim.sleep = sleep
    monkeypatch.setattr(module, "asyncio", shim)


# Counts retries in a fixed 1 s that also holds the forwarder's start; a start slower than
# about 0.7 s leaves room for only the first PATCH.
_FORWARDER_BACKOFF_TEST = (
    "tests/harnesses/claude_native/forwarder/test_session_lifecycle.py::"
    "test_forwarder_backs_off_external_session_id_mirror_after_transient_failure"
)


@pytest.fixture(autouse=True)
def _forwarder_backoff_window_covers_a_slow_start(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """After the 1 s window, also wait for the retry the test counts."""
    if sys.platform != "win32" or _base_nodeid(request) != _FORWARDER_BACKOFF_TEST:
        return
    from tests._helpers.polling import poll_until_async

    module = request.module
    start_server = module._start_failing_patch_server
    patch_times: list[float] = []

    def start_and_watch(*args: object, **kwargs: object):
        nonlocal patch_times
        started = start_server(*args, **kwargs)
        patch_times = started[3]
        return started

    real_sleep = asyncio.sleep

    async def sleep_until_retried(delay, *args, **kwargs):
        await real_sleep(delay, *args, **kwargs)
        if delay == 1.0:
            await poll_until_async(lambda: len(patch_times) >= 2, interval_s=0.01)

    monkeypatch.setattr(module, "_start_failing_patch_server", start_and_watch)
    _replace_module_sleep(monkeypatch, module, sleep_until_retried)


# A Codex launch from a linked git worktree also reads ``config/read`` to add the shared
# ``.git`` as a root (tests/harnesses/codex_native/test_fork_codex_worktree.py). These fake
# app servers only answer the plain launch, so their tests must not run from the checkout.
_CHECKOUT_INDEPENDENT_TEST_FILES = frozenset(
    f"tests/harnesses/codex_native/{name}"
    for name in (
        "session/test_resume_permissions.py",
        "session/test_terminal_prepare.py",
        "test_codex_native.py",
    )
)


@pytest.fixture(autouse=True)
def _run_outside_the_checkout(
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    """Start those tests in an empty folder, so a linked worktree changes nothing."""
    if _base_nodeid(request).split("::", 1)[0] in _CHECKOUT_INDEPENDENT_TEST_FILES:
        monkeypatch.chdir(tmp_path_factory.mktemp("outside-checkout"))


# A test run inside an Omnigent-routed Claude session inherits the gateway the session talks
# through, which makes the model catalog treat the endpoint as non-canonical and drop every row,
# and the tool-env file Claude Code sets, which the launch env keeps instead of its own.
_AMBIENT_CLAUDE_SESSION_ENV = ("ANTHROPIC_BASE_URL", "ANTHROPIC_CUSTOM_HEADERS", "CLAUDE_ENV_FILE")


@pytest.fixture(autouse=True)
def _no_ambient_claude_session_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the gateway and tool env of the developer's own Claude session out of tests."""
    for name in _AMBIENT_CLAUDE_SESSION_ENV:
        monkeypatch.delenv(name, raising=False)


_AMBIENT_USER_SETTINGS_TESTS = frozenset(
    f"tests/harnesses/claude_native/test_claude_native.py::{name}"
    for name in (
        "test_catalog_fingerprint_includes_ambient_gateway_url",
        "test_resolve_native_claude_config_subscription_uses_cli_login",
    )
)


@pytest.fixture(autouse=True)
def _claude_native_tests_use_an_empty_claude_config(
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    """Keep the developer's own ``~/.claude/settings.json`` out of the tests that compare env.

    Upstream tests isolate the home with ``HOME``, which Windows ignores for ``~``; the
    user's settings then add a gateway URL and its headers to the launch env and the catalog
    fingerprint. Other tests in the directory rely on the home they set, so only these opt in.
    """
    if sys.platform != "win32" or _base_nodeid(request) not in _AMBIENT_USER_SETTINGS_TESTS:
        return
    # The directory's own fixture clears the variable; this one must run after it.
    request.getfixturevalue("_ignore_ambient_claude_config_dir")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path_factory.mktemp("claude-config")))


# These upstream tests write the user's Claude settings under the ``HOME`` they set, which
# Windows ignores for ``~``: point Claude's config directory at that home's ``.claude``.
_HOME_USER_SETTINGS_TESTS = frozenset(
    {
        "tests/harnesses/claude_native/test_claude_native.py"
        "::test_subscription_provider_preserves_claude_configured_auth",
    }
)


@pytest.fixture(autouse=True)
def _claude_user_settings_follow_test_home(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Make ``$HOME/.claude/settings.json`` the user settings on Windows for the tests above."""
    if sys.platform != "win32" or _base_nodeid(request) not in _HOME_USER_SETTINGS_TESTS:
        return
    # The directory's own fixture clears the variable; this one must run after it.
    request.getfixturevalue("_ignore_ambient_claude_config_dir")
    home = request.getfixturevalue("_isolated_provider_config")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home / ".claude"))


# tests/harnesses/claude_native triage on Windows.
_CN = "tests/harnesses/claude_native/"
_CN_BRIDGE = f"{_CN}test_claude_native_bridge.py::"
_CN_MAIN = f"{_CN}test_claude_native.py::"
_CN_REAL_TMUX = "starts a real tmux server in a directory under /tmp, which Windows does not have"
_CN_HOOK_EXEC_FORM = (
    "asserts a POSIX shell hook string; Windows registers an exec-form command with an "
    "argument array (covered by test_claude_native_windows_hooks.py)"
)
_CN_MUX_PATH = "asserts the bare multiplexer name; Windows runs the resolved psmux path"
_CN_PTY = "needs a POSIX pty, SIGWINCH or loop.add_reader, none of which Windows has"
_CN_RESUME_HINT = "Windows prints the resume command in PowerShell syntax"
_CN_STDIO_SOCKET = (
    "reads the MCP server's stdio with select on pipes, which Windows only allows on sockets"
)

MARKER_ENTRIES = (
    *MARKER_ENTRIES,
    # Real tmux sessions under /tmp.
    MarkerEntry(f"{_CN}test_claude_native_copy_mode.py", "posix_only", _CN_REAL_TMUX),
    *(
        MarkerEntry(
            f"{_CN}test_claude_native_overdrawn_prompt.py::{name}", "posix_only", _CN_REAL_TMUX
        )
        for name in (
            "test_real_overdrawn_composer_is_repainted_before_the_wait_gives_up",
            "test_pane_liveness_reads_the_requested_pane",
            "test_repaint_missing_target_does_not_signal_another_pane",
            "test_repaint_reaches_a_claude_outside_the_pane_tree",
            "test_a_held_message_repaints_a_claude_outside_the_pane_tree",
        )
    ),
    MarkerEntry(
        f"{_CN}test_claude_native_readiness_exit.py::test_message_to_real_dead_terminal_reports_exit",
        "posix_only",
        _CN_REAL_TMUX,
    ),
    *(
        MarkerEntry(f"{_CN_BRIDGE}{name}", "posix_only", "binds its ingress socket under /tmp")
        for name in (
            "test_http_ingress_advertises_absolute_socket_path",
            "test_http_ingress_authenticates_before_draining_a_bounded_body",
            "test_http_ingress_defaults_to_unix_socket",
            "test_http_ingress_reaps_sockets_of_dead_owners",
            "test_http_ingress_refuses_symlinked_socket_root",
        )
    ),
    # POSIX path literals.
    *(
        MarkerEntry(
            f"{_CN}test_claude_native_billing_notice.py::"
            f"test_resolves_actual_bridge_from_launch_args[{case}]",
            "posix_only",
            "uses /tmp/... as an absolute path, which is relative on Windows",
        )
        for case in ("args0-expected0", "args1-expected1")
    ),
    MarkerEntry(
        f"{_CN_MAIN}test_align_working_directory_raises_when_recorded_path_missing",
        "posix_only",
        "asserts the path in POSIX form; the message carries the Windows form",
    ),
    # Fork behaviour the upstream assertion does not know.
    MarkerEntry(
        f"{_CN}test_claude_native_daemon.py::test_run_with_remote_server_detach_prints_resume_hint",
        "posix_only",
        _CN_RESUME_HINT,
    ),
    MarkerEntry(
        f"{_CN_MAIN}test_local_run_persists_launch_state_on_fresh_session",
        "posix_only",
        _CN_RESUME_HINT,
    ),
    *(
        MarkerEntry(
            f"{_CN}test_claude_native_router_hook_settings.py::{name}",
            "posix_only",
            _CN_HOOK_EXEC_FORM,
        )
        for name in (
            "test_router_hook_registered_when_router_dir_set",
            "test_both_routing_hooks_coexist_with_the_policy_hooks",
            "test_the_route_turn_hook_is_registered_above_its_own_request_budget",
        )
    ),
    # test_claude_native_bridge.py: POSIX hook strings, /bin/sh relays and select on pipes.
    *(
        MarkerEntry(f"{_CN_BRIDGE}{name}", "posix_only", _CN_HOOK_EXEC_FORM)
        for name in (
            "test_augment_claude_args_injects_mcp_and_hooks",
            "test_augment_claude_args_observes_worktree_moves",
            "test_augment_claude_args_allows_reading_session_attachments",
            "test_augment_claude_args_registers_permission_command_hook",
            "test_augment_claude_args_registers_user_prompt_submit_policy_hook",
            "test_augment_claude_args_registers_policy_hook_for_failed_tool_calls",
            "test_framework_context_hook_starts_python_only_for_pending_context",
            "test_lifecycle_hooks_record_through_the_relay_without_starting_python",
            "test_lifecycle_hook_runs_python_only_when_the_relay_missed_the_event",
            "test_lifecycle_hook_runs_python_soon_when_the_relay_accepts_no_connections",
            "test_lifecycle_hook_runs_python_after_a_timeout_that_sent_nothing",
            "test_turn_ends_session_rotation_and_a_missing_relay_run_the_python_hook",
            "test_relay_hook_failures_reach_the_sessions_hook_stderr_file",
            "test_policy_hook_runs_python_soon_when_the_relay_accepts_no_connections",
        )
    ),
    *(
        MarkerEntry(f"{_CN_BRIDGE}{name}", "posix_only", _RELAY_SH)
        for name in (
            "test_policy_hook_command_answers_inside_no_policy_allow_window",
            "test_late_no_policy_allow_cannot_reopen_window_after_sys_add_policy",
            "test_curl_evaluate_policy_command_round_trips",
            "test_curl_evaluate_policy_command_keeps_the_relay_token_private",
            "test_message_display_shell_command_round_trips",
        )
    ),
    *(
        MarkerEntry(f"{_CN_BRIDGE}{name}", "posix_only", _CN_STDIO_SOCKET)
        for name in (
            "test_mcp_server_initialize_omits_blocked_channel_capability",
            "test_channel_server_relays_active_omnigent_tools",
            "test_serve_mcp_survives_handler_exception_and_keeps_serving",
            "test_relay_mcp_cancellation_releases_pending_approval[notification]",
        )
    ),
    *(
        MarkerEntry(f"{_CN_BRIDGE}{name}", "posix_only", _CN_MUX_PATH)
        for name in (
            "test_inject_control_key_sends_named_keystroke",
            "test_kill_session_issues_kill_session_on_target",
            "test_inject_slash_command_clears_draft_pastes_literal_then_enter",
        )
    ),
    MarkerEntry(
        f"{_CN_BRIDGE}test_background_agent_mark_parses_each_complete_appended_line_once",
        "posix_only",
        "its transcript writer opens the file in text mode, so Windows writes CRLF",
    ),
    MarkerEntry(
        f"{_CN_BRIDGE}"
        "test_read_transcript_items_from_offset_stops_before_a_record_past_its_byte_limit",
        "posix_only",
        "its transcript writer opens the file in text mode, so Windows writes CRLF",
    ),
    *(
        MarkerEntry(
            f"tests/harnesses/claude_native/{name}",
            "posix_only",
            "expects the POSIX hook command or a /tmp bridge folder; Windows runs argv hooks "
            "(test_claude_native_windows_hooks.py, test_windows_hook_transport.py)",
        )
        for name in (
            "test_caller_settings.py::test_merge_preserves_config_guard_with_caller_settings",
            "test_claude_native_router_hook_settings.py::"
            "test_an_older_hook_without_instructions_update_never_blocks_the_prompt",
            "test_config_edit_guard.py::test_settings_guard_edits_to_live_loaded_claude_config",
            "test_config_edit_guard.py::test_every_hook_command_sets_its_own_path",
            "test_config_edit_guard.py::test_user_status_line_keeps_the_session_path",
            "test_config_edit_guard.py::test_plugin_dir_bundles_are_denied",
            "test_config_edit_guard.py::test_no_bundle_adds_no_plugin_rule",
        )
    ),
    # test_claude_native.py: terminals, pty and the POSIX env wrapper.
    *(
        MarkerEntry(f"{_CN_MAIN}{name}", "posix_only", _CN_PTY)
        for name in (
            "test_attach_reconnects_through_real_websocket_bounce",
            "test_attach_exits_on_real_websocket_close_with_4404",
            "test_read_fd_removes_reader_when_cancelled",
            "test_read_fd_removes_reader_after_reading",
            "test_attach_local_terminal_closes_ws_when_terminal_probe_reports_gone",
            "test_attach_local_terminal_drains_output_before_relay_close",
            "test_attach_local_terminal_propagates_relay_close_during_offline_probe",
            "test_attach_local_terminal_surfaces_terminal_probe_errors",
            "test_resume_workspace_action_tty_down_enter_selects_move",
            "test_resume_workspace_action_tty_escape_leaves",
        )
    ),
    *(
        MarkerEntry(f"{_CN_MAIN}{name}", "posix_only", reason)
        for name, reason in (
            (
                "test_claude_tool_env_gives_heredoc_commands_eof_on_stdin",
                "runs a bash heredoc through the tool-env script",
            ),
            (
                "test_materialized_session_spec_is_valid_terminal_metadata",
                "expects a bash terminal; Windows declares PowerShell terminals",
            ),
            (
                "test_run_preflights_local_tmux",
                "needs a real stdin file descriptor under pytest capture",
            ),
            (
                "test_resume_copy_id_is_fresh_while_a_live_claude_has_the_copy_open",
                "starts the POSIX sleep command as the live Claude",
            ),
            (
                "test_bedrock_config_for_native_claude_resolves_auth_command",
                "runs the POSIX printf as the auth command",
            ),
            (
                "test_catalog_fingerprint_changes_when_the_cli_is_upgraded[True]",
                "resolves the wrapped launch through the POSIX env command",
            ),
            (
                "test_can_attach_direct_tmux_true_when_socket_local_and_tmux_present",
                "puts a fake tmux script on PATH, which Windows does not take for a program",
            ),
        )
    ),
)

# tests/harnesses/claude_native/forwarder: transcripts written in text mode carry CRLF, so the
# byte offsets the tests compute are off by one per line.
_CN_FORWARDER = f"{_CN}forwarder/"
_CN_CRLF = (
    "writes its transcript in text mode, so Windows adds a CR to every line and shifts offsets"
)

# Modules whose skipif decorators call os.geteuid() at import, which Windows lacks.
_GETEUID_AT_IMPORT_MODULES = (f"{_CN_FORWARDER}test_diagnostics.py",)


@contextlib.contextmanager
def windows_geteuid_shim() -> Iterator[None]:
    """Give ``os`` a non-root ``geteuid`` while one test module is imported on Windows."""
    if hasattr(os, "geteuid"):
        yield
        return
    os.geteuid = lambda: 1000  # type: ignore[attr-defined]
    try:
        yield
    finally:
        del os.geteuid  # type: ignore[attr-defined]


@contextlib.contextmanager
def _posix_fsdecode_shim() -> Iterator[None]:
    """Decode bytes like POSIX ``os.fsdecode``; Windows raises on bytes that are not UTF-8."""
    real = os.fsdecode

    def fsdecode(name: str | bytes) -> str:
        return name.decode("utf-8", "surrogateescape") if isinstance(name, bytes) else real(name)

    os.fsdecode = fsdecode  # type: ignore[assignment]
    try:
        yield
    finally:
        os.fsdecode = real


# Parametrized with ``os.fsdecode`` of undecodable bytes at import; the fork file imports it.
_FSDECODE_AT_IMPORT_MODULES = (
    "tests/inner/test_terminal.py",
    "tests/inner/test_terminal_fork.py",
)


# tests/onboarding Copilot: the fork counts only an installed SDK 2.x, and installing it also
# downloads its runtime (test_copilot_sdk_legacy_fork.py has the fork's versions).
_COPILOT_AUTH = "tests/onboarding/test_copilot_auth.py::"
_SDK_DETECTION_TESTS = frozenset(
    f"{_COPILOT_AUTH}test_copilot_sdk_installed_{name}"
    for name in (
        "true_when_spec_found",
        "false_when_spec_missing",
        "false_when_module_not_found",
    )
)
MARKER_ENTRIES = (
    *MARKER_ENTRIES,
    MarkerEntry(
        f"{_COPILOT_AUTH}test_install_copilot_sdk_runs_command_then_rechecks",
        "skip",
        "deliberate on every OS: SDK 2.x needs its runtime downloaded after the pip install",
    ),
)


@pytest.fixture(autouse=True)
def _sdk_2_metadata_for_upstream_detection_tests(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Report SDK 2.x as installed, so those tests decide by the import spec they fake."""
    if _base_nodeid(request) not in _SDK_DETECTION_TESTS:
        return
    from omnigent.onboarding import copilot_auth

    def version(name: str) -> str:
        if name != "microsoft-copilot-sdk":
            raise copilot_auth.importlib.metadata.PackageNotFoundError(name)
        return "2.0.0"

    monkeypatch.setattr(copilot_auth.importlib.metadata, "version", version)


@contextlib.contextmanager
def _databricks_sdk_stub_shim() -> Iterator[None]:
    """Let a module import ``databricks.sdk.config`` where the SDK is not installed."""
    try:
        import databricks.sdk.config  # noqa: F401
    except ImportError:
        names = ("databricks", "databricks.sdk", "databricks.sdk.config")
    else:
        yield
        return
    saved = {name: sys.modules.get(name) for name in names}
    stubs = {name: types.ModuleType(name) for name in names}
    stubs["databricks"].sdk = stubs["databricks.sdk"]  # type: ignore[attr-defined]
    stubs["databricks.sdk"].config = stubs["databricks.sdk.config"]  # type: ignore[attr-defined]
    sys.modules.update(stubs)
    try:
        yield
    finally:
        for name, module in saved.items():
            if module is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = module


# Imports the Databricks SDK at module level; its tests that call it skip without the SDK.
_OPENAI_AGENTS = "tests/inner/test_openai_agents_sdk_executor.py"
# The second one imports the first, which a CI part may not collect itself.
_DATABRICKS_SDK_AT_IMPORT_MODULES = (_OPENAI_AGENTS, "tests/inner/test_sdk_resize_notices.py")
_DATABRICKS_SDK_TESTS |= {
    f"{_OPENAI_AGENTS}::{name}"
    for name in (
        "test_get_openai_client_profile_uses_callback_auth",
        "test_get_openai_client_invalid_profile_raises_auth_error",
        "test_get_openai_client_invalid_profile_with_env_fallback_warns",
    )
}
MARKER_ENTRIES = (
    *MARKER_ENTRIES,
    MarkerEntry(
        f"{_OPENAI_AGENTS}::test_gateway_turn_without_sh_reports_the_auth_failure",
        "posix_only",
        "without sh, Windows refuses a gateway with no Databricks profile at construction "
        "(test_openai_agents_sdk_executor_fork.py)",
    ),
)


@pytest.hookimpl(wrapper=True)
def pytest_make_collect_report(collector: pytest.Collector) -> Generator[None, object, object]:
    """Import the listed modules with their POSIX ``os`` shim, so they collect on Windows."""
    path = getattr(collector, "path", None)
    relative = ""
    if sys.platform == "win32" and isinstance(collector, pytest.Module) and path is not None:
        with contextlib.suppress(ValueError):
            relative = path.relative_to(collector.config.rootpath).as_posix()
    if relative in _GETEUID_AT_IMPORT_MODULES:
        shim = windows_geteuid_shim
    elif relative in _FSDECODE_AT_IMPORT_MODULES:
        shim = _posix_fsdecode_shim
    elif relative in _DATABRICKS_SDK_AT_IMPORT_MODULES:
        shim = _databricks_sdk_stub_shim
    else:
        return (yield)
    with shim():
        return (yield)


MARKER_ENTRIES = (
    *MARKER_ENTRIES,
    *(
        MarkerEntry(f"{_CN_FORWARDER}test_transcript_cursors.py::{name}", "posix_only", _CN_CRLF)
        for name in (
            "test_forwarder_start_at_end_uses_byte_offset_for_new_lines",
            "test_relocation_during_batch_preserves_unread_result_without_reposting",
            "test_forwarder_skips_to_end_on_stale_byte_cursor_state",
            "test_forwarder_skips_to_end_on_out_of_range_byte_cursor_without_fingerprint",
            "test_forwarder_does_not_replay_after_compaction",
            "test_validated_transcript_state_preserves_seen_source_ids_on_stale_reset",
        )
    ),
    MarkerEntry(
        f"{_CN_FORWARDER}test_settlement.py::test_partial_transcript_tail_does_not_promote_pending_settle",
        "posix_only",
        _CN_CRLF,
    ),
    MarkerEntry(
        f"{_CN_FORWARDER}test_transport.py::test_forwarder_caps_tool_output_before_request_body_limit",
        "posix_only",
        _CN_CRLF,
    ),
    MarkerEntry(
        f"{_CN_FORWARDER}test_subagent_discovery.py::"
        "test_subagent_watcher_posts_external_subagent_start_for_new_meta",
        "posix_only",
        "polls the state file with read_text while the forwarder replaces it; Windows refuses "
        "the read during the replace",
    ),
    MarkerEntry(
        "tests/inner/test_codex_hooks_generation_fork.py::"
        "test_a_codex_cli_without_hook_trust_gets_no_policy_hook",
        "skip",
        "fork change on every platform: with policies attached, a Codex too old to trust hooks "
        "is refused instead of running its tools ungated "
        "(tests/inner/test_codex_sdk_policy_hook.py pins the refusal)",
    ),
)

# forwarder/test_diagnostics.py collects through the geteuid shim; these cases need POSIX
# permission bits or fifos, which Windows lacks.
_CN_FORWARDER_DIAGNOSTICS = f"{_CN_FORWARDER}test_diagnostics.py::"
_CN_DENY_BY_MODE = "denies reads with chmod 0o000, which Windows ignores"

MARKER_ENTRIES = (
    *MARKER_ENTRIES,
    *(
        MarkerEntry(f"{_CN_FORWARDER_DIAGNOSTICS}{name}", "posix_only", _CN_DENY_BY_MODE)
        for name in (
            "test_denied_transcript_read_is_not_cached_as_zero_cost",
            "test_relocated_unreadable_transcript_keeps_the_saved_cursor",
            "test_transcript_shape_treats_unsearchable_ancestor_and_unreadable_file_as_unusable",
        )
    ),
    MarkerEntry(
        f"{_CN_FORWARDER_DIAGNOSTICS}test_transcript_shape_separates_readable_absent_and_unusable"
        "[fifo-unusable]",
        "posix_only",
        "creates a fifo with os.mkfifo, which Windows lacks",
    ),
    MarkerEntry(
        f"{_CN}test_caller_settings.py::"
        "test_merge_keeps_order_bridge_controls_and_caller_status_metadata",
        "posix_only",
        "asserts the POSIX status-line shim, which Windows rewrites to a python -I -m argv",
    ),
    MarkerEntry(
        f"{_CN}test_caller_settings.py::"
        "test_terminal_composition_keeps_baseline_and_isolates_outputs",
        "posix_only",
        "asserts POSIX mode 0o600, a #! script, os.openpty and a backslash path in `env -S`",
    ),
    MarkerEntry(
        f"{_CN}test_claude_native_settings_validation.py::"
        "test_validator_preserves_selected_environment_wrapper_and_policy",
        "posix_only",
        "models POSIX `env` wrappers, /bin and /opt executables and a `/` read root; "
        "Windows launches Claude directly",
    ),
    MarkerEntry(
        "tests/terminals/test_registry.py::test_stale_liveness_cleanup_preserves_real_replacement",
        "posix_only",
        "asserts the tmux socket file exists; a psmux socket is never a file",
    ),
)

# tests/host/test_connect.py (W-374 triage)
_CONNECT = "tests/host/test_connect.py::"

MARKER_ENTRIES = (
    *MARKER_ENTRIES,
    MarkerEntry(
        f"{_CONNECT}test_host_discovers_harness_skills_without_a_runner",
        "posix_only",
        "sets only HOME and symlinks the workspace under it; Windows expanduser reads USERPROFILE",
    ),
    MarkerEntry(
        f"{_CONNECT}test_handle_model_options_serves_the_claude_catalog",
        "posix_only",
        "expects a subscription source that only ambient Claude CLI detection supplies, "
        "which the hermetic provider fixture disables",
    ),
    MarkerEntry(
        f"{_CONNECT}test_handle_launch_fails_for_bad_workspace",
        "posix_only",
        "asserts the raw path in the log text; the logger escapes Windows backslashes",
    ),
    MarkerEntry(
        f"{_CONNECT}test_hello_advertises_the_workspace_socket_only_while_it_runs[True]",
        "posix_only",
        "asserts a /tmp AF_UNIX socket path; Windows has no workspace socket and "
        "Path turns it into backslashes",
    ),
    MarkerEntry(
        f"{_CONNECT}test_reap_orphans_never_steals_tracked_runner_exit_code",
        "posix_only",
        "spawns python3 and polls for a zombie through psutil; neither exists on Windows",
    ),
    MarkerEntry(
        f"{_CONNECT}test_reap_orphans_never_steals_the_host_owned_chrome_exit_code",
        "posix_only",
        "spawns python3 and polls for a zombie through psutil; neither exists on Windows",
    ),
    MarkerEntry(
        f"{_CONNECT}test_failed_codex_login_start_closes_app_server",
        "posix_only",
        "its 10 ms start timeout expires before a Windows process spawn assigns the child",
    ),
    MarkerEntry(
        f"{_CONNECT}test_live_host_does_not_repeat_unchanged_readiness",
        "posix_only",
        "its 400 x 5 ms poll returns early on the 15.6 ms Windows loop clock, "
        "so the test stops before the worker thread runs",
    ),
    MarkerEntry(
        f"{_CONNECT}test_launch_cancelled_midspawn_does_not_leak_untracked_runner",
        "posix_only",
        "patches subprocess.Popen with a mock, which breaks the isinstance check in the "
        "Windows runner shutdown",
    ),
    MarkerEntry(
        f"{_CONNECT}test_host_reads_a_file_named_as_the_workspace_root",
        "posix_only",
        "writes the fixture with Path.write_text, which stores CRLF on Windows, "
        "then compares LF content",
    ),
    MarkerEntry(
        f"{_CONNECT}test_run_host_process_announces_session_log_dir_on_start",
        "posix_only",
        "asserts a forward-slash ~/.omnigent display path; Windows keeps backslashes",
    ),
    MarkerEntry(
        "tests/runner/test_app_claude_native_launch_args.py::"
        "test_claude_terminal_launch_env_expands_the_pane_locale_default",
        "posix_only",
        "the pane adds its UTF-8 locale default only off Windows (_apply_utf8_locale_default)",
    ),
    MarkerEntry(
        "tests/runner/test_app_claude_native_launch_args.py::"
        "test_claude_terminal_env_unsets_tmux_for_bash_tool_commands",
        "posix_only",
        "sources the tmux-scrub env file through a POSIX bash; Windows bash.exe can be the "
        "WSL launcher, which cannot read a Windows path",
    ),
    *(
        MarkerEntry(
            "tests/runner/test_app_claude_native_launch_args.py::"
            "test_auto_create_claude_terminal_seeds_env_chdir_with_relative_config_dir"
            f"[{case}]",
            "posix_only",
            "asserts the trust key as str(resolve()); Windows keys projects by as_posix() "
            "(tests/runner/test_claude_terminal_launch_env_windows.py)",
        )
        for case in (
            "relative-config",
            "empty-config",
            "wrapped-user-scopes",
            "direct-user-scopes",
        )
    ),
)

# tests/runner/test_environment_filesystem.py, which the Windows stable subset runs whole
_ENV_FS = "tests/runner/test_environment_filesystem.py::"
_POSIX_ABSOLUTE_URL = (
    "builds the absolute URL as '/' plus a POSIX path; a Windows drive path becomes '/C:...', "
    "which the runner treats as outside the session's reach"
)
_CRLF_FIXTURE = (
    "writes the fixture with Path.write_text, which stores CRLF on Windows, "
    "then compares LF content"
)

MARKER_ENTRIES = (
    *MARKER_ENTRIES,
    MarkerEntry(
        f"{_ENV_FS}test_delete_refused_by_permissions_is_403",
        "posix_only",
        "seals the parent with chmod(0o500), which does not stop deletes on Windows",
    ),
    MarkerEntry(
        f"{_ENV_FS}test_delete_unlistable_nonempty_directory_is_not_treated_as_empty",
        "posix_only",
        f"denies listing with chmod(0o000), which Windows ignores, and {_POSIX_ABSOLUTE_URL}",
    ),
    MarkerEntry(
        f"{_ENV_FS}test_absolute_delete_without_exit_status_is_a_failure",
        "posix_only",
        f"fakes a failed POSIX rm command and {_POSIX_ABSOLUTE_URL}",
    ),
    MarkerEntry(
        f"{_ENV_FS}test_write_outside_workspace_accepted_for_an_unconfined_environment",
        "posix_only",
        _POSIX_ABSOLUTE_URL,
    ),
    MarkerEntry(
        f"{_ENV_FS}test_edit_and_delete_outside_workspace_round_trip",
        "posix_only",
        _POSIX_ABSOLUTE_URL,
    ),
    MarkerEntry(
        f"{_ENV_FS}test_read_file_content_has_no_agent_line_cap",
        "posix_only",
        _CRLF_FIXTURE,
    ),
    MarkerEntry(
        f"{_ENV_FS}test_multi_repo_routes_bind_session_git_and_preserve_repository_metadata",
        "posix_only",
        _CRLF_FIXTURE,
    ),
    MarkerEntry(
        f"{_ENV_FS}test_intent_to_add_file_is_listed_and_diffed_as_created",
        "posix_only",
        _CRLF_FIXTURE,
    ),
    MarkerEntry(
        f"{_ENV_FS}test_default_read_still_follows_a_symlink_into_a_read_grant",
        "posix_only",
        _CRLF_FIXTURE,
    ),
    MarkerEntry(
        "tests/inner/test_os_env_grant_reach.py::test_delete_under_a_searchable_unreadable_directory",
        "posix_only",
        "makes the parent search-only with chmod(0o300), which Windows ignores",
    ),
    MarkerEntry(
        "tests/inner/test_os_env_grant_reach.py::test_delete_refused_by_permissions_is_not_reported_missing",
        "posix_only",
        "seals the parent with chmod(0o500), which does not stop deletes on Windows",
    ),
    MarkerEntry(
        "tests/inner/test_os_env_grant_reach.py::test_delete_refuses_when_safe_traversal_is_unavailable",
        "posix_only",
        "fails os.open inside upstream's dir_fd walker, which Windows replaces "
        "(tests/inner/test_os_env_delete_windows.py)",
    ),
)

# Upstream timing tests that can fail on a slow Windows machine or during process shutdown.
# Non-strict xfail keeps a pass a pass and stops one slow run from failing the sweep.
if sys.platform == "win32":
    MARKER_ENTRIES = (
        *MARKER_ENTRIES,
        MarkerEntry(
            "tests/inner/test_claude_model_access.py::"
            "test_relay_cuts_endless_chunk_stream_at_total_deadline",
            "xfail",
            "Windows timing: the relay has 100 ms in all to forward a chunk, and one full garbage "
            "collection of a large sweep process takes longer (250 ms measured)",
        ),
        MarkerEntry(
            "tests/inner/test_codex_native_executor.py::"
            "test_shell_wait_timeout_and_cancellation_do_not_consume_followup",
            "xfail",
            "times out on a slow Windows shell shutdown about once in ten runs",
        ),
    )


# Upstream test helpers the fork replaces while the upstream tests that call them run on
# Windows, keyed by test file: (module holding the replacements, helper names).
_UPSTREAM_HELPER_REPLACEMENTS: dict[str, tuple[str, tuple[str, ...]]] = {
    "tests/harnesses/claude_native/test_claude_native_bridge.py": (
        "tests.harnesses.claude_native.test_claude_native_bridge_windows",
        ("_picker_bridge_dir", "_redirect_home"),
    ),
    "tests/tools/test_local.py": (
        "tests.tools.test_local_windows",
        ("_run_runner_with_request",),
    ),
}


# Upstream test files whose fake runners ignore the graceful stop request, so Windows would
# wait the full 30 s grace before each kill.
_SHORT_STOP_GRACE_FILES = frozenset({"tests/host/test_connect.py"})


@pytest.fixture(autouse=True)
def _short_windows_stop_grace_for_upstream_tests(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Skip the 30 s graceful-stop wait before the kill in the files listed above."""
    if sys.platform != "win32":
        return
    path = request.node.nodeid.replace("\\", "/").split("::", 1)[0]
    if path not in _SHORT_STOP_GRACE_FILES:
        return
    from omnigent.inner import windows_process_shutdown

    real_stop = windows_process_shutdown.stop_processes
    monkeypatch.setattr(
        windows_process_shutdown,
        "stop_processes",
        lambda processes, **kwargs: real_stop(processes, **{"grace_seconds": 0.5, **kwargs}),
    )


# Upstream tests that clear os.environ yet still call Path.home(), which on Windows needs
# USERPROFILE. These node id prefixes keep the real home for them.
_REAL_HOME_TEST_PREFIXES = (
    "tests/inner/test_claude_sdk_executor.py::TestConstructor::",
    "tests/inner/test_claude_sdk_executor.py::TestResolveGatewayEnv::",
)


@pytest.fixture(autouse=True)
def _real_home_for_upstream_tests(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Keep ``Path.home()`` working for the tests above after they clear the environment."""
    if sys.platform != "win32":
        return
    if not request.node.nodeid.replace("\\", "/").startswith(_REAL_HOME_TEST_PREFIXES):
        return
    real_home = Path.home()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: real_home))


@pytest.fixture(autouse=True)
def _windows_helpers_for_upstream_tests(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Give upstream tests the fork's Windows-aware version of the helpers they call."""
    if sys.platform != "win32":
        return
    path = request.node.nodeid.replace("\\", "/").split("::", 1)[0]
    replacement = _UPSTREAM_HELPER_REPLACEMENTS.get(path)
    if replacement is None:
        return
    import importlib

    fork_module = importlib.import_module(replacement[0])
    upstream_module = importlib.import_module(path.removesuffix(".py").replace("/", "."))
    for name in replacement[1]:
        monkeypatch.setattr(upstream_module, name, getattr(fork_module, name))


# test_claude_native_bridge.py: the Windows variants live in test_claude_native_bridge_windows.py
_CN_BRIDGE_UPSTREAM = "tests/harnesses/claude_native/test_claude_native_bridge.py::"
_CN_BRIDGE_WINDOWS_VARIANT = (
    "the Windows variant lives in "
    "tests/harnesses/claude_native/"
    "test_claude_native_bridge_windows.py"
)
MARKER_ENTRIES = (
    *MARKER_ENTRIES,
    *(
        MarkerEntry(f"{_CN_BRIDGE_UPSTREAM}{name}", "posix_only", _CN_BRIDGE_WINDOWS_VARIANT)
        for name in (
            "test_augment_claude_args_keeps_permission_hook_without_launch_session_id",
            "test_augment_claude_args_materializes_api_key_helper",
            "test_claude_global_config_path_removes_dot_dot_like_path_join",
            "test_claude_pane_state_distinguishes_dead_pane_from_unanswered_probe",
            "test_display_cost_approval_popup_builds_detached_tmux_command",
            "test_display_cost_approval_popup_honors_config_file_override",
            "test_ensure_trusted_creates_config_when_missing",
            "test_ensure_trusted_declines_auto_default_question_for_onboarded_user",
            "test_ensure_trusted_idempotent_does_not_rewrite",
            "test_ensure_trusted_preserves_existing_state",
            "test_ensure_trusted_seeds_legacy_config_when_present",
            "test_ensure_trusted_updates_a_symlinked_config_in_place",
            "test_generated_claude_subprocesses_pin_runner_tmpdir",
            "test_inject_user_message_pastes_content_then_submits",
            "test_inject_user_message_restores_an_occupied_input_box_first[model-picker]",
            "test_inject_user_message_restores_an_occupied_input_box_first[rewind]",
            "test_read_hook_events_from_offset_skips_existing_prefix",
            "test_read_message_deltas_skips_partial_trailing_line",
            "test_read_transcript_items_from_offset_skips_existing_prefix",
            "test_read_transcript_line_cursor_migration_preserves_legacy_source_ids",
            "test_statusline_shell_command_captures_and_chains",
            "test_write_tmux_target_persists_socket_and_target",
        )
    ),
    *(
        MarkerEntry(
            f"{_CN_BRIDGE_UPSTREAM}{name}",
            "posix_only",
            "asserts POSIX mode bits, which are not the Windows ACL contract",
        )
        for name in ("test_prepare_bridge_dir_restricts_filesystem_permissions",)
    ),
    # test_codex_model_catalog.py: the Windows-safe half lives in test_codex_model_catalog_fork.py
    MarkerEntry(
        "tests/inner/test_codex_model_catalog.py::"
        "test_required_brokered_catalog_is_bundled_private_and_credential_free",
        "posix_only",
        "asserts POSIX mode bits; the credential-free half runs in "
        "tests/inner/test_codex_model_catalog_fork.py",
    ),
    # test_environment_filesystem.py: Windows variants in test_environment_filesystem_fork.py
    *(
        MarkerEntry(
            f"tests/runner/test_environment_filesystem.py::{name}",
            "posix_only",
            "the Windows variant lives in tests/runner/test_environment_filesystem_fork.py",
        )
        for name in (
            "test_content_search_rejects_invalid_helper_output",
            "test_search_scopes_to_a_subdirectory",
        )
    ),
    MarkerEntry(
        "tests/inner/test_acp_executor.py::test_operator_passthrough_reaches_spawned_agent",
        "posix_only",
        "inline -c code does not survive the Windows command splitter; the Windows "
        "variant lives in tests/inner/test_acp_executor_windows.py",
    ),
    # test_claude_native.py: Windows variants in test_claude_native_windows.py
    MarkerEntry(
        "tests/harnesses/claude_native/test_claude_native.py::"
        "test_claude_terminal_request_pins_launch_cwd",
        "posix_only",
        "the Windows launch env also carries PATH; the variant lives in "
        "tests/harnesses/claude_native/test_claude_native_windows.py",
    ),
    MarkerEntry(
        "tests/harnesses/claude_native/test_claude_native.py::"
        "test_resume_restores_attachments_using_the_launch_bridge",
        "posix_only",
        "the transcript JSON escapes Windows path backslashes; the variant lives in "
        "tests/harnesses/claude_native/test_claude_native_windows.py",
    ),
    MarkerEntry(
        "tests/runtime/harnesses/test_process_manager.py::"
        "test_release_reaps_term_resistant_process_when_graceful_wait_is_cancelled",
        "posix_only",
        "ignores SIGTERM, which Windows cannot deliver; the variant lives in "
        "tests/runtime/harnesses/test_process_manager_windows.py",
    ),
    MarkerEntry(
        "tests/runner/test_app_claude_native_launch_args.py::"
        "test_claude_terminal_launch_cwd_rejects_an_unsearchable_env_chdir_target",
        "posix_only",
        "chmod(0) does not make a directory unsearchable on Windows",
    ),
    MarkerEntry(
        "tests/test_acp_cli_harnesses.py::test_spawn_env_forwards_cwd_sandbox_and_quotes_command",
        "posix_only",
        "a Windows Path renders /work/space with backslashes; the variant lives in "
        "tests/test_acp_cli_harnesses_windows.py",
    ),
    MarkerEntry(
        "tests/cli/test_update_check.py::test_pip_invocation_pins_to_running_interpreter",
        "posix_only",
        "Windows quotes the interpreter natively; the variant lives in "
        "tests/cli/test_update_check_windows.py",
    ),
    MarkerEntry(
        "tests/inner/test_harness_sandbox_decoding.py::"
        "test_harness_credential_proxy_resolves_parent_secret",
        "posix_only",
        "the bwrap resolver also checks os.name; the variant lives in "
        "tests/inner/test_harness_sandbox_decoding_windows.py",
    ),
)


_PI_UPSTREAM = "tests/inner/test_pi_executor.py::"
_PI_POSIX_HELPER = "runs a POSIX shell helper or symlink; Windows does not start Pi"
MARKER_ENTRIES = (
    *MARKER_ENTRIES,
    *(
        MarkerEntry(f"{_PI_UPSTREAM}{name}", "posix_only", _PI_POSIX_HELPER)
        for name in (
            "test_gateway_bridge_authenticates_and_cancels_helper_on_shutdown",
            "test_gateway_close_reaps_a_refresh_no_request_awaits",
            "test_gateway_refresh_before_turn_outlasts_the_bridge_deadline",
            "test_gateway_refresh_falls_back_only_for_a_slow_helper",
            "test_gateway_refresh_reuses_process_and_fails_closed",
            "test_gateway_seeds_managed_settings_from_global_agent",
            "test_gateway_slow_refresh_rechecks_expiry_after_the_host_sleeps",
            "test_gateway_slow_refresh_reuses_only_an_unexpired_token",
        )
    ),
)

# test_connect.py: the Windows variants live in test_connect_windows.py
MARKER_ENTRIES = (
    *MARKER_ENTRIES,
    MarkerEntry(
        "tests/host/test_connect.py::test_host_recovery_loop_uses_opt_in_and_current_inventory",
        "posix_only",
        "the Windows recovery loop stays up for its sweeps; the variant lives in "
        "tests/host/test_connect_windows.py",
    ),
    MarkerEntry(
        "tests/host/test_connect.py::test_handle_list_dir_skips_a_name_that_is_not_utf8",
        "posix_only",
        "Windows file names are always valid text, so the fixture cannot be created",
    ),
)

# test_claude_sdk_executor.py: the Windows variant lives in test_claude_sdk_executor_windows.py
MARKER_ENTRIES = (
    *MARKER_ENTRIES,
    MarkerEntry(
        "tests/inner/test_claude_sdk_executor.py::test_claude_user_settings_env_reads_home_settings",
        "posix_only",
        "sets only HOME, which Path.home() ignores on Windows; the variant lives in "
        "tests/inner/test_claude_sdk_executor_windows.py",
    ),
)

# test_codex_executor.py: the Windows variants live in test_codex_executor_windows.py
_CODEX_UPSTREAM = "tests/inner/test_codex_executor.py::"
_CODEX_WINDOWS_VARIANT = (
    "asserts POSIX modes, symlinks or HOME; the Windows variant lives in "
    "tests/inner/test_codex_executor_windows.py"
)
MARKER_ENTRIES = (
    *MARKER_ENTRIES,
    *(
        MarkerEntry(f"{_CODEX_UPSTREAM}{name}", "posix_only", _CODEX_WINDOWS_VARIANT)
        for name in (
            "test_app_server_start_uses_real_home_for_private_inherited_codex_home",
            "test_disabled_mcp_applied_early_exit_relaunches_baseline",
            "test_disabled_mcp_second_early_exit_is_final",
            "test_materialize_codex_provider_config_backfills_only_missing_selected_provider",
            "test_materialize_codex_provider_config_skips_unusable_optional_source",
            "test_populate_codex_home_config_copies_remote_mcp_oauth_across_filesystems",
        )
    ),
)

# test_app_claude_native_launch_args.py skips a test with os.geteuid() at import.
_GETEUID_AT_IMPORT_MODULES = (
    *_GETEUID_AT_IMPORT_MODULES,
    "tests/runner/test_app_claude_native_launch_args.py",
)


def _short_tmp_parent_in_system_tempdir() -> Iterator[Path]:
    """Windows has no ``/tmp``: a short per-test parent under the system tempdir."""
    import tempfile
    import uuid

    parent = Path(tempfile.gettempdir()) / f"omni-ia-{uuid.uuid4().hex[:8]}"
    parent.mkdir(mode=0o700)
    try:
        yield parent
    finally:
        shutil.rmtree(parent, ignore_errors=True)


# Upstream fixtures the fork replaces on Windows, keyed by (test file, fixture name).
_UPSTREAM_FIXTURE_REPLACEMENTS = {
    **{
        (
            f"tests/runtime/harnesses/{name}",
            "short_tmp_parent",
        ): _short_tmp_parent_in_system_tempdir
        for name in (
            "test_executor_adapter.py",
            "test_human_wait_survives_idle_watchdog.py",
            "test_scaffold.py",
            "test_wedged_turn_recovery.py",
        )
    },
    # Makes its directory under /tmp.
    ("tests/inner/conftest.py", "short_tmp_parent"): _short_tmp_parent_in_system_tempdir,
}


@pytest.fixture(autouse=True)
def _scaffold_side_client_over_the_manager_endpoint(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Upstream's side client dials a Unix socket; Windows harnesses listen on loopback TCP."""
    if sys.platform != "win32" or not _base_nodeid(request).startswith(
        "tests/runtime/harnesses/test_scaffold.py::"
    ):
        return
    import httpx

    def side_client(socket_path: str) -> httpx.AsyncClient:
        manager = request.getfixturevalue("manager")
        entry = next(
            entry
            for conversation_id, entry in manager._entries.items()
            if str(manager.socket_path(conversation_id)) == socket_path
        )
        return httpx.AsyncClient(
            transport=entry.endpoint.make_transport(),
            base_url=entry.endpoint.base_url,
            headers=entry.client.headers,
        )

    monkeypatch.setattr(request.module, "_make_side_client", side_client)


@pytest.hookimpl(wrapper=True)
def pytest_fixture_setup(
    fixturedef: pytest.FixtureDef[object], request: pytest.FixtureRequest
) -> Generator[None, object, object]:
    """Run the fork's Windows version of the upstream fixtures listed above."""
    if sys.platform == "win32":
        source = fixturedef.baseid
        if not source.endswith(".py"):  # a conftest fixture's base id is its directory
            source = f"{source}/conftest.py"
        replacement = _UPSTREAM_FIXTURE_REPLACEMENTS.get((source, fixturedef.argname))
        if replacement is not None:
            fixturedef.func = replacement  # type: ignore[misc]
    return (yield)


# The upstream live content search links a file outside the workspace.
_CODEX_SYMLINK_TESTS = _CODEX_SYMLINK_TESTS | {
    "tests/runner/test_environment_filesystem.py::test_content_search_live_workspace",
}
# Upstream writes "aé" with the locale encoding: one byte per character under the Windows
# ANSI code page, so the 2-byte cap never truncates. The fork sibling writes UTF-8 explicitly.
MARKER_ENTRIES = (
    *MARKER_ENTRIES,
    MarkerEntry(
        "tests/runner/test_environment_filesystem.py::"
        "test_read_text_byte_cap_truncates_on_utf8_boundary",
        "posix_only",
        "write_text without an encoding writes cp1252 under the ANSI code page; the variant "
        "lives in tests/runner/test_environment_filesystem_fork.py",
    ),
)

# The test cleanup removes git object files, which git writes read-only; Windows refuses that.
MARKER_ENTRIES = (
    *MARKER_ENTRIES,
    MarkerEntry(
        "tests/runner/test_environment_filesystem.py::"
        "test_listings_sharing_a_failed_scan_each_report_it_and_the_next_listing_rescans",
        "posix_only",
        "its cleanup deletes read-only git object files, which Windows refuses",
    ),
)


# Windows sweep: CLI, REPL and terminal frontends
# A runner session's central outbound privacy turns the update notice off, and an MSI install's
# update folder replaces the upstream update check; tests run on such a machine inherit both.
_AMBIENT_RUNNER_ENV = (
    *_AMBIENT_RUNNER_ENV,
    "OMNIGENT_SERVER_OUTBOUND_PRIVACY",
    "OMNIGENT_UPDATE_URL",
    "OMNIGENT_UPDATE_SIGNER",
)


def _test_home_is_the_home() -> None:
    """Let a test's ``HOME`` choose the home directory, as it does on POSIX.

    Most upstream tests fake the home with ``HOME`` alone. Windows reads ``USERPROFILE``, so
    they would read, and some would write, the developer's own files. A test that also sets
    ``USERPROFILE`` gets that folder. A child process still reads its own ``USERPROFILE``.
    """
    import ntpath

    if hasattr(ntpath.expanduser, "_reads_test_home"):
        return
    windows_expanduser = ntpath.expanduser
    real = {name: os.environ.get(name) for name in ("HOME", "USERPROFILE")}

    def expanduser(path):  # type: ignore[no-untyped-def]
        home = os.environ.get("HOME")
        if home and home != real["HOME"]:
            text = os.fspath(path)
            if (
                os.environ.get("USERPROFILE") in (None, real["USERPROFILE"])
                and isinstance(text, str)
                and (text == "~" or text.startswith(("~/", "~\\")))
            ):
                return home + text[1:]
        return windows_expanduser(path)

    expanduser._reads_test_home = True  # type: ignore[attr-defined]
    ntpath.expanduser = expanduser


if os.name == "nt":
    _test_home_is_the_home()


_REAL_CONFIG = _REAL_HOME / ".omnigent" / "config.yaml"
# Stands in for the developer's config; a process has its own and each test starts without it.
_SCRATCH_CONFIG = Path(tempfile.gettempdir()) / f"omni-test-config-{os.getpid()}" / "config.yaml"


def _keep_the_real_config_out_of_tests() -> None:
    """Never let the developer's ``~/.omnigent/config.yaml`` be the config of a test.

    omnigent resolves that path once, at import, so a test that points HOME at a fake home
    afterwards still reads and writes the real file. Such a test now gets its fake home's config.
    """
    from omnigent import config
    from omnigent.onboarding import provider_config

    original = config.global_config_path

    @functools.wraps(original)
    def global_config_path(default_path: Path | None = None) -> Path:
        path = original(default_path)
        if path != _REAL_CONFIG and path.resolve() != _REAL_CONFIG:
            return path
        home = Path.home()
        if home.resolve() == _REAL_HOME:
            return _SCRATCH_CONFIG
        return home / ".omnigent" / "config.yaml"

    for module in list(sys.modules.values()):
        if getattr(module, "global_config_path", None) is original:
            module.global_config_path = global_config_path  # type: ignore[attr-defined]

    # The provider and ACP settings work out the same path on their own.
    provider_path = provider_config._config_path
    provider_config._config_path = lambda: str(global_config_path(Path(provider_path())))


_keep_the_real_config_out_of_tests()


class _EmptyCredentialManager:
    """A Windows Credential Manager without the developer's Codex login, so nothing is shared."""

    def _missing(self, *_args: object) -> None:
        error = OSError("no such credential in a test")
        error.winerror = 1168  # type: ignore[attr-defined]
        raise error

    CredRead = CredWrite = CredDelete = _missing


@pytest.fixture(autouse=True)
def _keep_codex_logins_out_of_the_real_credential_manager(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A test that starts Codex must not leave a login key on the developer's machine."""
    if os.name != "nt":
        return
    from omnigent.inner import codex_windows_mcp_login

    monkeypatch.setattr(codex_windows_mcp_login, "_windows_credentials", _EmptyCredentialManager)
    record = _SCRATCH_CONFIG.parent / "codex-mcp-login-shares.json"
    monkeypatch.setattr(codex_windows_mcp_login, "_record_path", lambda: record)


@pytest.fixture(autouse=True)
def _each_test_starts_without_a_config(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Drop what a test wrote in place of the developer's config."""
    yield
    monkeypatch.undo()  # a test may still replace os functions that rmtree uses
    if _SCRATCH_CONFIG.parent.exists():
        shutil.rmtree(_SCRATCH_CONFIG.parent, ignore_errors=True)


_TWO_PROCESS_SERVER = "two-process server mode needs POSIX process supervision; Windows refuses it"
_COPILOT_DATABRICKS = "Windows refuses the Databricks Copilot gateway (windows_copilot_gateway)"
_GLOBAL_SUBPROCESS_RUN = (
    "patches the process-wide subprocess.run with a fake that rejects capture_output, which "
    "the Windows setup prerequisite check (psmux version) also calls"
)
_LEGACY_CONSOLE_LINKS = (
    "rich drops OSC 8 links when the process console lacks VT processing (legacy Windows mode); "
    "the test Console does not pin legacy_windows=False"
)
_SERVER_LIFECYCLE = "tests/cli/test_server_lifecycle.py::"
_CONFIGURE_MODELS = "tests/cli/test_configure_models.py::"
MARKER_ENTRIES = (
    *MARKER_ENTRIES,
    MarkerEntry(
        f"{_CONFIGURE_MODELS}test_missing_cursor_cli_drillin_shows_install_and_login",
        "posix_only",
        "Windows gets no bash installer (tests/cli/test_setup_harness_states_fork.py)",
    ),
    *(
        MarkerEntry(
            f"{_SERVER_LIFECYCLE}test_pair_configuration_resolution[{case}]",
            "posix_only",
            _TWO_PROCESS_SERVER,
        )
        for case in ("foreground-config-parity", "ipv6-cli-bare", "ipv6-cli-bracketed")
    ),
    *(
        MarkerEntry(f"{_SERVER_LIFECYCLE}{name}", "posix_only", _POSIX_PATH_LITERALS)
        for name in (
            "test_server_status_json",
            "test_server_status_text_reports_log_path",
            "test_server_background_spawns",
            "test_server_background_reuses",
            "test_server_start_alias_still_starts_background_server",
        )
    ),
    *(
        MarkerEntry(target, "posix_only", _POSIX_PATH_LITERALS)
        for target in (
            "tests/cli/test_integration_slack.py::test_slack_logs_prints_path",
            "tests/cli/test_crash_handler.py::test_first_party_sdk_shown_even_in_site_packages",
            f"{_CONFIGURE_MODELS}test_setup_imports_openclaw_agents",
        )
    ),
    MarkerEntry(
        "tests/cli/test_crash_handler.py::test_save_report_writes_and_rotates",
        "posix_only",
        _MODE_BITS,
    ),
    *(
        MarkerEntry(f"tests/cli/test_backend.py::{name}", "posix_only", _LEGACY_CONSOLE_LINKS)
        for name in (
            "test_host_status_links_the_full_server_url_when_display_is_shortened",
            "test_host_status_links_the_daemon_log_path",
        )
    ),
    MarkerEntry(
        "tests/cli/test_backend.py::test_host_stop_foreign_daemon_reports_cleared_not_stopped",
        "posix_only",
        "fakes another user's daemon with an os.kill EPERM; the Windows stop verifies the pid "
        "with psutil and never calls os.kill",
    ),
    MarkerEntry(
        "tests/cli/test_backend.py::test_host_http_json_marks_connection_refused_unreachable",
        "posix_only",
        "Windows reports a refused loopback connect after about 2 s of SYN retries, so the "
        "test's 2 s timeout fires first",
    ),
    MarkerEntry(
        "tests/cli/test_chat.py::test_start_local_server_spawns_runner_as_sibling",
        "posix_only",
        "its fake Popen rejects creationflags, which the Windows server spawn passes",
    ),
    MarkerEntry(
        "tests/cli/test_host_daemon_env.py::"
        "test_host_daemon_env_preserves_proxy_vars_and_provider_secret_split",
        "posix_only",
        "sets HTTP_PROXY and http_proxy to different values; Windows environment names are "
        "case-insensitive",
    ),
    *(
        MarkerEntry(f"{_CONFIGURE_MODELS}{name}", "posix_only", _GLOBAL_SUBPROCESS_RUN)
        for name in (
            "test_cursor_install_now_invokes_runner_without_index",
            "test_antigravity_install_now_invokes_runner_without_index",
        )
    ),
    *(
        MarkerEntry(f"{_CONFIGURE_MODELS}{name}", "posix_only", _COPILOT_DATABRICKS)
        for name in (
            "test_copilot_menu_selects_databricks_profile_and_shows_it",
            "test_copilot_menu_databricks_choice_notes_stored_token_is_unused",
            "test_overview_copilot_row_reports_selected_databricks_backend",
            "test_copilot_menu_header_matches_the_effective_backend[auto-default-databricks]",
            "test_overview_copilot_row_matches_the_effective_backend[auto-default-databricks]",
        )
    ),
    *(
        MarkerEntry(
            f"tests/frontends/sdk/test_multiline_links.py::"
            f"test_streaming_link_split_across_chunks_keeps_complete_target[{flush}]",
            "posix_only",
            "prompt_toolkit's Windows console output writes cursor-visibility escapes into the "
            "captured stdout before the first streamed line",
        )
        for flush in ("newline", "space", "end")
    ),
    MarkerEntry(
        "tests/repl/test_logs_command.py::"
        "test_write_logs_zip_contains_only_explicit_current_session_files",
        "posix_only",
        "writes its log fixtures with write_text, which uses CRLF line endings on Windows",
    ),
    *(
        MarkerEntry(
            f"tests/repl/test_resume_picker.py::{name}",
            "posix_only",
            "drives the picker through a POSIX pty and termios",
        )
        for name in (
            "test_pick_conversation_tty_enter_selects_highlighted_row",
            "test_pick_conversation_tty_down_then_enter_selects_highlighted_row",
            "test_pick_conversation_tty_works_inside_running_event_loop",
            "test_pick_conversation_tty_down_crosses_page_boundary",
            "test_pick_conversation_tty_esc_cancels",
        )
    ),
)
# The upstream test links a log file to an alias path.
_CODEX_SYMLINK_TESTS = _CODEX_SYMLINK_TESTS | {
    "tests/repl/test_session_log_sdk.py::"
    "test_collect_log_files_skips_missing_directories_zips_and_duplicates",
}
# Windows sweep: import-console
# These modules call os.geteuid() only in skipif decorators at import.
_GETEUID_AT_IMPORT_MODULES = (
    *_GETEUID_AT_IMPORT_MODULES,
    "tests/cli/test_cli.py",
    "tests/host/test_mcp_inventory.py",
)

# Upstream modules that fail at import on Windows and cannot collect without an upstream edit.
_IMPORT_FAILURES = {
    "tests/dev/test_dogfood.py": (
        "dev/dogfood/dogfood.py imports fcntl at module level; the dogfood updater needs "
        "Linux systemd user services"
    ),
    "tests/host/test_chrome_browser_host.py": (
        "parametrizes with signal.SIGHUP at import; upstream skips the whole module on Windows "
        "(fake Chrome uses POSIX signals)"
    ),
    "tests/host/test_chrome_profile_setup.py": (
        "imports test_chrome_browser_host, which needs signal.SIGHUP at import; upstream skips "
        "the module on Windows (fake Chrome uses POSIX pipes)"
    ),
    "tests/host/test_crash_reporting.py": (
        "parametrizes a Windows-skipped test with signal.SIGHUP at import; the 12 portable tests "
        "pass on Windows when the module collects"
    ),
    "tests/host/test_runner_zygote.py": (
        "parametrizes with signal.SIGKILL at import; the runner zygote forks and is POSIX-only "
        "(upstream marks the module posix_only)"
    ),
    "tests/inner/test_private_harness_home.py": (
        "imports pwd at module level; it checks the private CLI home of a sandbox Windows "
        "does not have"
    ),
    "tests/terminals/test_program_status.py": (
        "imports tty (termios) at module level; the program-status PTY relay is POSIX-only "
        "(Windows coverage: tests/terminals/test_program_status_windows.py)"
    ),
    "tests/test_host_daemon_telemetry_helpers.py": (
        "imports the pexpect E2E module test_host_daemon_telemetry_env_e2e, which Windows "
        "does not collect"
    ),
    "tests/test_terminal_screen_helper.py": (
        "imports pexpect, which is not installed on Windows; upstream skips the module there"
    ),
}
_WINDOWS_COLLECTION_ERRORS = (*_WINDOWS_COLLECTION_ERRORS, *_IMPORT_FAILURES)

_CLI = "tests/cli/test_cli.py::"
_NATIVE_CONSOLE_REFUSED = (
    "omni claude/codex refuse to attach the Windows console; Windows starts native sessions "
    "from the web UI"
)
_CLI_SUBPROCESS_PROXY = (
    "patches omnigent.cli.subprocess.run to fake node/tmux; on Windows omnigent.cli.subprocess "
    "is the fork's argv-rewriting proxy, so the probe in cli_config runs the real binary"
)
_DIRECTORY_MODE_BITS = "denies access with POSIX directory mode bits, which Windows ignores"

MARKER_ENTRIES = (
    *MARKER_ENTRIES,
    *(MarkerEntry(path, "posix_only", reason) for path, reason in _IMPORT_FAILURES.items()),
    *(
        MarkerEntry(f"{_CLI}{name}", "posix_only", _NATIVE_CONSOLE_REFUSED)
        for name in (
            "test_codex_command_resume_binds_session_and_passes_unknown_args",
            "test_codex_command_bare_resume_requests_picker",
            "test_codex_command_session_legacy_alias_routes_to_session_id",
            "test_codex_command_session_and_resume_mutually_exclusive",
            "test_codex_command_env_var_passes_command_to_run_codex_native",
            "test_codex_command_honors_config_command_when_env_absent",
            "test_codex_command_env_var_overrides_config_command",
            "test_codex_cli_persists_raw_args_not_config_merged",
            "test_codex_cli_no_pass_through_persists_empty_args",
            "test_codex_args_no_config_is_cli_args_only",
            "test_codex_cli_rejects_runner_owned_transport_args",
            "test_claude_command_resume_binds_session_and_passes_unknown_args",
            "test_claude_command_short_r_binds_omnigent_session",
            "test_claude_command_bare_resume_requests_picker",
            "test_claude_command_session_legacy_alias_routes_to_session_id",
            "test_claude_command_session_and_resume_mutually_exclusive",
            "test_claude_command_profile_startup_threads_profiler",
            "test_claude_command_use_native_config_bypasses_databricks_auth",
            "test_claude_command_flag_is_deprecated",
            "test_claude_applies_auto_open_conversation_config",
            "test_codex_applies_auto_open_conversation_config",
        )
    ),
    *(
        MarkerEntry(f"{_CLI}{name}", "posix_only", _CLI_SUBPROCESS_PROXY)
        for name in (
            "test_node_dependency_problem_too_old",
            "test_node_version_trims_and_handles_failure",
            "test_tmux_dependency_problem_too_old",
            "test_warn_missing_harness_dependencies_lists_all_gaps",
        )
    ),
    MarkerEntry(
        f"{_CLI}test_bundle_reports_inaccessible_skill_paths", "posix_only", _DIRECTORY_MODE_BITS
    ),
    MarkerEntry(
        f"{_CLI}test_manage_kimi_harness_not_installed_shows_hint_returns",
        "posix_only",
        "expects the bash installer, which Windows is not told to run "
        "(tests/cli/test_setup_harness_states_fork.py)",
    ),
    MarkerEntry(
        "tests/host/test_mcp_inventory.py::"
        "test_unreadable_plugin_install_path_skips_only_that_plugin",
        "posix_only",
        _DIRECTORY_MODE_BITS,
    ),
    MarkerEntry(
        "tests/host/test_mcp_inventory.py::test_a_status_path_that_is_not_a_regular_file_is_ignored",
        "posix_only",
        "creates the non-regular status path with os.mkfifo, which Windows lacks",
    ),
    MarkerEntry(
        f"{_CLI}test_bundle_upload_rewrites_mcp_file_only_when_a_value_expands",
        "posix_only",
        _CRLF_FIXTURE,
    ),
    MarkerEntry(f"{_CLI}test_config_set_global_writes_file", "posix_only", _POSIX_PATH_LITERALS),
    MarkerEntry(
        f"{_CLI}test_qwen_auth_configured_reads_settings_selected_type", "posix_only", _HOME_ONLY
    ),
    MarkerEntry(
        f"{_CLI}test_setup_invalid_provider_is_a_user_error_not_a_crash",
        "posix_only",
        "expects the full config path; pytest's temp dir lies under the Windows user profile, "
        "so the error shows it home-relative",
    ),
)

# Windows sweep: host daemon, service and CLI
_HOST = "tests/host/"
_DAEMON_LIFECYCLE = f"{_HOST}test_daemon_lifecycle.py::"
_CLI_HOST = f"{_HOST}test_cli_host.py::"
_DATABRICKS_CREDENTIAL = f"{_HOST}test_databricks_credential.py::"
_FLOCK_LIFECYCLE = (
    "needs fcntl.flock; on Windows the daemon, workspace and maintenance locks "
    "report 'unavailable' and the host falls back to the recorded-pid check"
)
_HOST_SERVICE = "launchd/systemd host service; Windows refuses host services by design"
_WARM_POD = "warm-pool bootstrap runs inside a Linux sandbox Pod (fcntl, /run, exec)"
_HOME_AND_SYSTEMROOT = (
    "the subprocess environment carries HOME but not USERPROFILE or SYSTEMROOT; "
    "Windows Path.home() and Winsock need them"
)
_CLEARED_PROFILE = (
    "clears os.environ, dropping the USERPROFILE the host keeps for runners "
    "(WINDOWS_ENV_PASSTHROUGH); Windows Path.home() then fails"
)
_SIGHUP_HELPER = "its helper module tests/host/test_chrome_browser_host.py reads signal.SIGHUP"

MARKER_ENTRIES = (
    *MARKER_ENTRIES,
    *(
        MarkerEntry(f"{_DAEMON_LIFECYCLE}{name}", "posix_only", _FLOCK_LIFECYCLE)
        for name in (
            "test_acquire_flocks_the_record_and_preserves_content",
            "test_acquire_creates_record_when_absent",
            "test_different_targets_can_be_claimed_concurrently",
            "test_record_flock_is_held_states",
            "test_background_daemon_claims_record_before_connecting",
            "test_background_daemon_loser_exits_before_connecting",
            "test_daemon_owner_is_live_flock_then_pid",
            "test_live_daemon_conflict_uses_flock_then_pid",
            "test_workspace_lock_admits_one_daemon_per_host_and_workspace",
            "test_daemon_yields_when_another_daemon_holds_the_workspace",
            "test_daemon_yields_to_an_older_version_daemon_on_the_workspace",
            "test_daemon_without_flock_yields_to_current_workspace_record",
            "test_daemon_bounds_its_total_workspace_probe_time",
            "test_read_daemon_records_loads_old_records_and_skips_lock_files",
        )
    ),
    *(
        MarkerEntry(f"{_CLI_HOST}{name}", "posix_only", _FLOCK_LIFECYCLE)
        for name in (
            "test_foreground_host_holds_the_workspace_lock_while_connected",
            "test_foreground_host_exits_before_connecting_when_the_workspace_is_held",
            "test_foreground_host_connects_once_a_starting_daemon_yields_the_workspace",
            "test_claim_foreground_workspace_names_the_daemon_holding_it",
        )
    ),
    MarkerEntry(
        f"{_HOST}test_maintenance.py::test_permanent_lock_failure_does_not_retry_forever",
        "posix_only",
        _FLOCK_LIFECYCLE,
    ),
    MarkerEntry(
        f"{_DAEMON_LIFECYCLE}test_monitor_terminates_after_record_delete",
        "posix_only",
        "unlinks the record while the 10 ms ownership poll may hold it open; Windows "
        "refuses to delete an open file (host stop deletes it only after the daemon exits)",
    ),
    *(
        MarkerEntry(f"{_CLI_HOST}{name}", "posix_only", _HOST_SERVICE)
        for name in (
            "test_host_enable_subcommand_installs_user_service",
            "test_host_enable_lets_running_turns_finish_before_replacing_the_host",
            "test_host_enable_does_not_wait_on_a_dead_daemon",
            "test_host_enable_keeps_running_host_when_wrapper_is_missing",
        )
    ),
    *(
        MarkerEntry(f"{_HOST}test_service.py::{name}", "posix_only", _HOST_SERVICE)
        for name in (
            "test_enable_launchd_user_service",
            "test_disable_launchd_user_service",
            "test_disable_launchd_tolerates_stale_print_during_async_unload",
            "test_disable_launchd_removes_plist_even_when_job_never_unloads",
            "test_enable_systemd_user_service",
            "test_wrapper_launched_service_survives_interpreter_cache_cleanup",
            "test_wrapper_command_keeps_quoted_words",
            "test_service_persists_explicit_host_credentials_privately",
        )
    ),
    *(
        MarkerEntry(f"{_HOST}test_warm_bootstrap.py::{name}", "posix_only", _WARM_POD)
        for name in (
            "test_private_assignment_and_credential_free_status",
            "test_same_assignment_retries_do_not_rewrite_private_file",
            "test_bound_pod_cannot_change_assignment",
            "test_concurrent_allocators_cannot_overwrite_assignment",
            "test_uid_is_rechecked_when_reading_or_building_environment",
            "test_host_waits_then_execs_existing_host_command_with_assigned_environment",
            "test_termination_forwards_to_preparation_and_allows_restart",
            "test_prepare_environment_output_redaction_and_restart",
            "test_idle_containers_terminate_promptly",
            "test_activation_line_does_not_wait_for_websocket_stdin_close",
            "test_preparation_failure_never_starts_host",
        )
    ),
    MarkerEntry(
        f"{_CLI_HOST}test_host_stop_treats_zombie_daemon_as_dead",
        "posix_only",
        "makes a zombie child with os.fork",
    ),
    MarkerEntry(
        f"{_CLI_HOST}test_host_stop_drops_stale_foreign_daemon_record",
        "posix_only",
        "injects EPERM through os.kill; Windows stops a daemon through the creation-time "
        "checked process-tree stop in omnigent/host/windows_daemon.py",
    ),
    *(
        MarkerEntry(f"{_DATABRICKS_CREDENTIAL}{name}", "posix_only", _MODE_BITS)
        for name in ("test_sidecar_records_broker_coords_privately",)
    ),
    *(
        MarkerEntry(f"{_DATABRICKS_CREDENTIAL}{name}", "posix_only", _HOME_AND_SYSTEMROOT)
        for name in (
            "test_cli_reads_complete_sidecar_during_host_reconfiguration",
            "test_token_cli_retries_outage_but_preserves_rejection",
        )
    ),
    MarkerEntry(
        f"{_HOST}test_jcode_databricks.py::TestConnectJcodeGatewayEnv::"
        "test_writes_session_private_config_and_returns_env",
        "posix_only",
        _POSIX_PATH_LITERALS,
    ),
    MarkerEntry(
        f"{_HOST}test_jcode_databricks.py::TestConnectJcodeGatewayEnv::"
        "test_home_0700_and_config_0600",
        "posix_only",
        _MODE_BITS,
    ),
    *(
        MarkerEntry(
            f"{_HOST}test_git_clone.py::{name}",
            "posix_only",
            "its last assertion reads POSIX 0o750 mode bits; the kept-content and "
            "no-follow assertions before it pass on Windows",
        )
        for name in (
            "test_failed_clone_keeps_a_replaced_directory_and_its_permissions",
            "test_failed_clone_does_not_follow_a_symlink_swapped_in",
        )
    ),
    *(
        MarkerEntry(
            f"{_HOST}test_local_server.py::"
            f"test_process_runtime_ownership_uses_its_environment_and_working_directory[{case}]",
            "posix_only",
            "gives the process home as HOME; on Windows the home is USERPROFILE, as "
            "Path.home() reads it",
        )
        for case in ("owner-None-True", "owner-~/.omnigent-True", "owner-~///.omnigent-True")
    ),
    MarkerEntry(
        f"{_HOST}test_mcp_tools.py::test_http_worker_inherits_only_network_settings",
        "posix_only",
        "sets NO_PROXY and no_proxy to different values; Windows environment names are "
        "case-insensitive",
    ),
    MarkerEntry(
        f"{_HOST}test_skills.py::test_session_catalog_handles_host_skill_symlink_race",
        "posix_only",
        "injects the race through os.readlink, which Windows Path.resolve() does not call",
    ),
    MarkerEntry(
        f"{_HOST}test_skill_content.py::"
        "test_installed_skill_identity_survives_collisions_and_invocation_filters",
        "posix_only",
        "creates a skill directory named toolkit:lint; Windows file names cannot contain ':'",
    ),
    *(
        MarkerEntry(f"{_HOST}test_connect.py::{name}", "posix_only", _SIGHUP_HELPER)
        for name in (
            "test_the_switch_never_answers_on_for_a_chrome_whose_supervisor_died",
            "test_the_chrome_browser_switch_explains_why_it_cant_turn_on",
        )
    ),
    MarkerEntry(
        f"{_HOST}test_connect.py::"
        "test_handle_launch_does_not_ask_to_install_a_resolvable_pi_that_never_answers",
        "posix_only",
        "puts an extensionless #!/bin/sh pi launcher on PATH, which Windows does not resolve",
    ),
    MarkerEntry(
        f"{_HOST}test_acp_env.py::test_acp_env_exclusion_reaches_vendor_through_daemon_and_runner",
        "posix_only",
        _CLEARED_PROFILE,
    ),
)


@pytest.fixture(autouse=True)
def _hide_real_user_skills_from_host_walk(monkeypatch: pytest.MonkeyPatch) -> None:
    """Apply ``_hide_real_user_skills`` to ``discover_host_skills`` too.

    That walk calls the parser's own ``_discover_skills``. Windows puts ``%TEMP%``
    under the user profile, so the host's extracted agent bundle walks up into the
    real ``~/.agents/skills`` past a test's patched ``Path.home()``.
    """
    from omnigent.spec import parser

    discover = parser._discover_skills

    def discover_skipping_real_home(skills_dir: Path, *args: object, **kwargs: object) -> list:
        if skills_dir.resolve() in _REAL_HOME_SKILL_DIRS:
            return []
        return discover(skills_dir, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(parser, "_discover_skills", discover_skipping_real_home)


def _keep_windows_system_root() -> None:
    """Keep SYSTEMROOT in isolated runtimes; Windows sockets fail to load without it."""
    from tests._helpers import live_server

    original = live_server.isolated_process_env
    if getattr(original, "_keeps_system_root", False):
        return

    def isolated_process_env(*args: object, **kwargs: object) -> dict[str, str]:
        env = original(*args, **kwargs)  # type: ignore[arg-type]
        present = {name.upper() for name in env}
        for name in ("SYSTEMROOT", "WINDIR"):
            if name not in present and name in os.environ:
                env[name] = os.environ[name]
        return env

    isolated_process_env._keeps_system_root = True  # type: ignore[attr-defined]
    isolated_process_env._sets_userprofile = True  # type: ignore[attr-defined]
    for module in list(sys.modules.values()):
        if getattr(module, "isolated_process_env", None) is original:
            module.isolated_process_env = isolated_process_env  # type: ignore[attr-defined]


if os.name == "nt":
    _keep_windows_system_root()


# Windows sweep: onboarding
_ONB = "tests/onboarding/"
_ONB_SANDBOX_SCRIPT = (
    "runs a script rendered for the Linux sandbox through the local sh/bash; on Windows "
    "`bash` resolves to the WSL launcher and the script sees Windows paths and no python3"
)
_ONB_UPLOAD_SOURCE = (
    "expects the local upload source as the POSIX string /tmp/...; Windows Path uses backslashes"
)
_ONB_NATIVE_REFUSED = (
    "native Cursor, Kiro, Goose and Antigravity are refused on Windows by design "
    "(omnigent/native/windows_harness_gate.py), so readiness reports False"
)
_ONB_NATIVE_DEVIN_TMUX = (
    "uses native Devin, refused on Windows by design (windows_harness_gate.py), and Windows "
    "readiness never runs the `tmux -V` probe (psmux replaces tmux)"
)
_ONB_WHICH_HIDES_PSMUX = (
    "stubs shutil.which for every name, so the Windows native gate finds no psmux and reports "
    "the native harness False before the binary probe"
)
_ONB_SHEBANG_FAKE = (
    "fakes the CLI as an extensionless shebang script, which Windows cannot find on PATH or start"
)
_ONB_ACCOUNT_SHEBANG = (
    f"{_ONB_SHEBANG_FAKE} "
    "(Windows variants: tests/onboarding/test_fork_harness_accounts_windows.py)"
)
_ONB_OPENCODE_BASH = (
    "pins or runs the POSIX `bash -c` OpenCode installer; a bare `bash` is the WSL launcher on "
    "Windows, which installs through PowerShell (tests/onboarding/test_fork_harness_cli.py)"
)
MARKER_ENTRIES = (
    *MARKER_ENTRIES,
    *(
        MarkerEntry(f"{_ONB}sandboxes/test_base.py::{name}", "posix_only", _ONB_SANDBOX_SCRIPT)
        for name in (
            "test_supervise_host_command_restarts_only_on_crash",
            "test_supervise_host_command_clamps_the_restart_backoff",
            "test_capture_logs_tails_host_stdout_and_newest_process_logs",
            "test_start_host_resolves_home_and_creates_workspace_in_one_command",
            "test_materialized_config_routes_pi_to_the_gateway",
            "test_render_host_config_write_command_creates_config_from_scratch",
            "test_render_host_config_write_command_honors_omnigent_config_home",
            "test_render_host_config_write_command_merges_providers_and_replaces_other_keys",
            "test_render_host_config_write_command_survives_hostile_yaml_content",
            "test_render_host_config_write_command_replaces_previously_injected_entries",
            "test_render_host_config_write_command_empty_payload_removes_injected_config",
            "test_render_host_config_write_command_preserves_user_created_entries",
            "test_render_host_config_write_command_rename_after_user_edit_leaves_no_stale_default",
            "test_render_host_config_write_command_interrupted_write_keeps_complete_file",
            "test_render_host_config_write_command_empty_payload_without_marker_is_noop",
            "test_render_host_config_write_command_corrupt_marker_degrades_to_additive",
        )
    ),
    # Every test that runs the pod script through local bash: they hang or pass depending on
    # whether a WSL distribution answers, so the whole family is marked.
    *(
        MarkerEntry(
            f"{_ONB}sandboxes/test_kubernetes.py::{name}", "posix_only", _ONB_SANDBOX_SCRIPT
        )
        for name in (
            "test_failed_clone_removes_scoped_credential_config",
            "test_clone_credentials_keep_launch_token_out_of_argv_and_config",
            "test_clone_credential_config_is_private_at_creation",
            "test_credential_wiring_drift_aborts_before_clone",
            "test_empty_launch_token_aborts_before_clone",
            "test_disconnected_broker_keeps_ambient_git_token_helper",
            "test_credential_python_ignores_workspace_package_shadow",
            "test_credential_python_ignores_pythonpath_package_shadow",
            "test_workspace_prep_classifies_checkout_at_target",
            "test_workspace_prep_refuses_malformed_directory_repo",
            "test_workspace_prep_refuses_concurrent_target_writer",
        )
    ),
    *(
        MarkerEntry(
            f"{_ONB}sandboxes/test_lambda_microvm_start_host.py::{name}",
            "posix_only",
            _ONB_SANDBOX_SCRIPT,
        )
        for name in (
            "test_a_crashed_host_is_restarted_by_the_supervisor",
            "test_host_config_json_is_installed_before_the_host_starts",
            "test_second_run_keeps_the_checkout_and_starts_the_host",
        )
    ),
    MarkerEntry(
        f"{_ONB}sandboxes/test_daytona.py::test_put_ships_file_via_filesystem_api",
        "posix_only",
        _ONB_UPLOAD_SOURCE,
    ),
    MarkerEntry(
        f"{_ONB}sandboxes/test_microsandbox.py::test_put_copies_via_guest_fs",
        "posix_only",
        _ONB_UPLOAD_SOURCE,
    ),
    *(
        MarkerEntry(f"{_ONB}test_harness_readiness.py::{name}", "posix_only", _ONB_NATIVE_REFUSED)
        for name in (
            *(
                f"test_cli_harness_configured_only_when_binary_installed[{spelling}]"
                for spelling in (
                    "cursor-native",
                    "native-cursor",
                    "kiro-native",
                    "native-kiro",
                    "antigravity-native",
                    "native-antigravity",
                    "goose-native",
                    "native-goose",
                )
            ),
            "test_antigravity_native_requires_credential",
            "test_unanswered_version_probe_still_requires_antigravity_credential",
            "test_native_cursor_keys_off_binary_not_api_key",
            "test_configured_harness_map_reports_version_too_low_for_outdated_clis",
            "test_timed_out_version_probe_reports_cli_unresponsive_and_passes_launch_gates",
            "test_configured_harness_map_all_true_with_clis",
        )
    ),
    *(
        MarkerEntry(
            f"{_ONB}test_harness_readiness.py::{name}", "posix_only", _ONB_NATIVE_DEVIN_TMUX
        )
        for name in (
            "test_native_readiness_requires_supported_tmux",
            "test_native_readiness_recovers_when_tmux_is_repaired",
            "test_configured_harness_map_probes_tmux_once",
            "test_undecodable_tmux_version_reads_as_unavailable",
        )
    ),
    *(
        MarkerEntry(
            f"{_ONB}test_harness_readiness.py::{name}", "posix_only", _ONB_WHICH_HIDES_PSMUX
        )
        for name in (
            "test_auth_aware_native_harness_reports_binary_missing",
            "test_configured_harness_map_gates_only_cli_harnesses",
            *(
                f"test_pi_readiness_uses_selected_executable[{case}]"
                for case in (
                    "None-0.85.1-True-OMNIGENT_PI_PATH",
                    "None-0.85.1-True-HARNESS_PI_PATH",
                    "0.84.1-0.85.1-True-OMNIGENT_PI_PATH",
                    "0.84.1-0.85.1-True-HARNESS_PI_PATH",
                )
            ),
        )
    ),
    MarkerEntry(
        f"{_ONB}test_harness_readiness.py::test_unanswered_pi_version_probe_is_not_reported_as_outdated",
        "posix_only",
        _ONB_SHEBANG_FAKE,
    ),
    MarkerEntry(
        f"{_ONB}test_harness_readiness.py::test_configured_harness_map_probes_codex_readiness_once",
        "posix_only",
        "Windows keeps native Codex readiness in its own cache entry per spelling (keyed on "
        "psmux), so Codex is probed once per entry, not once per map",
    ),
    *(
        MarkerEntry(f"{_ONB}test_harness_accounts.py::{name}", "posix_only", _ONB_ACCOUNT_SHEBANG)
        for name in (
            "test_cancelled_claude_probe_kills_descendants",
            "test_claude_and_pi_probes_use_supported_json_commands",
            "test_claude_logout_uses_supported_cli",
            "test_codex_explicit_revocation_is_expired",
            "test_codex_login_and_logout_use_app_server",
            "test_codex_login_rejects_non_https_verification_url",
            "test_codex_probe_reads_chatgpt_identity_from_app_server",
            "test_codex_probe_skips_notifications_buffered_before_response",
            "test_codex_refresh_token_is_only_requested_explicitly",
            "test_inconclusive_and_logged_out_probes_are_not_expired",
            "test_opencode_probe_includes_env_and_config_sources",
            "test_opencode_probe_returns_only_non_secret_metadata",
        )
    ),
    *(
        MarkerEntry(f"{_ONB}test_harness_install.py::{name}", "posix_only", _ONB_SHEBANG_FAKE)
        for name in (
            "test_try_install_prepends_resolved_dir_so_login_can_find_binary",
            "test_install_harness_cli_refreshes_user_local_bin",
        )
    ),
    *(
        MarkerEntry(f"{_ONB}test_harness_install.py::{name}", "posix_only", _ONB_OPENCODE_BASH)
        for name in (
            "test_opencode_install_never_removes_v1_package",
            "test_install_harness_cli_runs_opencode_guard_and_install",
            "test_try_install_opencode_reports_the_v1_guard_refusal",
            "test_opencode_install_script_blocks_when_v1_present",
            "test_opencode_install_script_installs_when_v1_absent",
        )
    ),
    MarkerEntry(
        f"{_ONB}test_interactive.py::test_select_arrow_keys_work_in_both_cursor_modes",
        "posix_only",
        "drives the menu through the POSIX pty module, which needs termios",
    ),
    MarkerEntry(
        f"{_ONB}test_secrets.py::test_secrets_file_created_0600_even_under_permissive_umask",
        "posix_only",
        _MODE_BITS,
    ),
)

# Windows Copilot readiness also requires the microsoft-copilot-sdk package, which the Windows
# test environment never installs; with it installed these tests run.
if sys.platform == "win32":
    import importlib.util

    if importlib.util.find_spec("copilot") is None:
        MARKER_ENTRIES = (
            *MARKER_ENTRIES,
            *(
                MarkerEntry(
                    f"{_ONB}test_harness_readiness.py::{name}",
                    "skip",
                    "Windows Copilot readiness requires the microsoft-copilot-sdk package, "
                    "which this environment does not install",
                )
                for name in (
                    "test_copilot_ready_via_gh_cli_login_without_stored_token",
                    "test_copilot_ready_via_default_databricks_provider",
                    "test_copilot_ready_via_databricks_workspace_profile",
                )
            ),
        )


# Onboarding tests point HOME at a temporary home (ambient detection, Hermes, provider
# config, CLI wiring cleanup). Windows reads the home directory from USERPROFILE, so the
# fixture below mirrors the test's HOME there and the tests keep running.
@pytest.fixture(autouse=True)
def _userprofile_follows_test_home(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Make ``monkeypatch.setenv("HOME", ...)`` also set USERPROFILE in onboarding tests."""
    if sys.platform != "win32":
        return
    if not request.node.nodeid.replace("\\", "/").startswith(_ONB):
        return
    setenv = monkeypatch.setenv

    def setenv_mirroring_home(name: str, value: str, prepend: str | None = None) -> None:
        setenv(name, value, prepend)
        if name == "HOME":
            setenv("USERPROFILE", value)

    monkeypatch.setenv = setenv_mirroring_home  # type: ignore[method-assign]


# Windows sweep: root (top-level tests/test_*.py)
_SWEEP_NO_USERPROFILE = (
    "replaces os.environ with a dict without USERPROFILE; the acp and pi spawn-env "
    "builders call Path.home(), which Windows cannot resolve then"
)
_SWEEP_DELETED_CWD = "removes the current working directory, which Windows refuses while in use"
_SWEEP_REFUSED_CONNECT = (
    "expects an immediate ConnectionRefusedError from a closed loopback port; Windows "
    "retries a refused connect for about 2 s, past the test's 1 s timeout"
)
_SWEEP_SH_SCRIPT = (
    "runs an extensionless #!/bin/sh script as the opener or CLI, which Windows cannot "
    "execute or find on PATH without a PATHEXT suffix"
)
_SWEEP_JSON_BACKSLASH = (
    "splices a Windows path unescaped into JSON config, so its backslashes break it"
)
_SWEEP_O_NONBLOCK = "its e2e diagnostic helper opens files with os.O_NONBLOCK, which Windows lacks"
_SWEEP_PID_RANGE = (
    "2147483648 overflows a POSIX pid_t but is a valid Windows process id, so the dead "
    "owner's directory is correctly reaped"
)
_SWEEP_WINDOWS_SHELLS = (
    "pins zsh as $SHELL; Windows declares its pwsh, powershell and cmd terminals"
)
_SWEEP_GH_CONFIG = "expects gh's ~/.config/gh; gh on Windows keeps its login under %APPDATA%"
_SWEEP_POSIX_ABSOLUTE = "uses /-rooted paths as absolute paths; Windows needs a drive or UNC root"
_SWEEP_CRLF = "writes its fixture in text mode, so Windows adds a CR to every line"
_SWEEP_NON_UTF8_NAME = (
    "creates a file name with a non-UTF-8 byte; Windows names are UTF-16, so the bytes "
    "path raises UnicodeDecodeError instead of the OSError the test skips on"
)
_SWEEP_INVALID_NAME = "puts '?' in a directory name, which Windows file names cannot hold"
_SWEEP_PATH_ONLY_ENV = (
    "starts the server with a PATH-only environment; without SYSTEMROOT a Windows Python "
    "child cannot load Winsock (_overlapped)"
)
_SWEEP_PLAIN_AB = (
    "its host helper captures stdout with a plain 'ab' handle, which a Windows child writes "
    "at its own offset over the other writer's line; product process logs are append-only "
    "(tests/test_process_logging_fork.py)"
)
# Features Windows refuses or lacks by design.
_SWEEP_KIRO_GATED = (
    "native Kiro stays gated off on Windows until its load-buffer paste is verified "
    "against psmux (windows_harness_gate)"
)
_SWEEP_POSIX_UNINSTALLER = (
    "runs scripts/uninstall_oss.sh; Windows uninstalls with the setup program"
)
_SWEEP_REPRO_ENV = (
    "dev/repro_env runs in the Linux CI reproduction sandbox (killpg, waitid, AF_UNIX relays)"
)
_SWEEP_RESILIENCE_LAB = (
    "the native resilience lab freezes process groups with SIGSTOP and reads logs through "
    "dir_fd and O_NOFOLLOW, which Windows lacks"
)
MARKER_ENTRIES = (
    *MARKER_ENTRIES,
    *(
        MarkerEntry(target, "posix_only", _SWEEP_NO_USERPROFILE)
        for target in (
            "tests/test_agent_spawn_env_canary.py::test_acp_agent_declaration_passes_only_what_it_names",
            "tests/test_agent_spawn_env_canary.py::test_real_builder_does_not_leak_host_secrets[acp]",
            "tests/test_agent_spawn_env_canary.py::test_real_builder_does_not_leak_host_secrets[pi]",
            "tests/test_agent_spawn_env_canary.py::test_real_builder_honors_operator_passthrough[acp]",
            "tests/test_agent_spawn_env_canary.py::test_real_builder_honors_operator_passthrough[pi]",
            "tests/test_agent_spawn_env_canary.py::test_real_builder_preserves_forge_cli_settings[acp]",
            "tests/test_agent_spawn_env_canary.py::test_real_builder_preserves_forge_cli_settings[pi]",
            "tests/test_agent_spawn_env_canary.py::test_real_builder_still_yields_a_usable_environment[acp]",
            "tests/test_agent_spawn_env_canary.py::test_real_builder_still_yields_a_usable_environment[pi]",
            "tests/test_agent_spawn_env_canary.py::test_real_builders_pass_browser",
            "tests/test_agent_spawn_env_canary.py::test_real_builders_pass_git_ca_paths",
            "tests/test_agent_spawn_env_canary.py::test_real_builders_pass_node_extra_ca_certs",
            "tests/test_agent_spawn_env_canary.py::test_real_builders_pass_ssh_auth_sock",
            "tests/test_agent_spawn_env_canary.py::test_real_builders_pass_variables_forwarded_for_the_session",
            "tests/test_agent_spawn_env_canary.py::test_real_builders_strip_desktop_session",
        )
    ),
    *(
        MarkerEntry(target, "posix_only", _SWEEP_DELETED_CWD)
        for target in (
            "tests/test_config.py::test_load_effective_config_returns_global_when_cwd_deleted",
            "tests/test_config.py::test_load_local_config_explicit_path_unaffected_by_missing_cwd",
            "tests/test_config.py::test_load_local_config_returns_empty_when_cwd_deleted",
        )
    ),
    *(
        MarkerEntry(target, "posix_only", _MODE_BITS)
        for target in (
            "tests/test_configuration_profile.py::test_reviewed_import_and_recovery[accept]",
            "tests/test_git_credential_github.py::test_configure_host_gh_writes_hosts_yml",
            "tests/test_hermes_native_bridge.py::test_write_policy_hook_config_creates_expected_files",
            "tests/test_install_ledger.py::test_install_ledger_round_trip_and_mode",
            "tests/test_opencode_native_bridge.py::test_copy_opencode_database_for_fork_releases_claims",
            "tests/test_opencode_native_bridge.py::test_ensure_auth_secret_is_stable_and_0600",
            "tests/test_opencode_native_bridge.py::test_prepare_bridge_dir_creates_xdg_roots",
            "tests/test_opencode_native_bridge.py::test_seed_opencode_auth_copies_user_auth",
            "tests/test_opencode_native_provider.py::test_write_opencode_instructions_writes_global_agents_md",
            "tests/test_opencode_native_provider.py::test_write_provider_config_is_0600_and_valid_json",
            "tests/test_ui_fixture_configuration.py::test_mock_config_backup_survives_and_blocks_overwrite",
            "tests/test_ui_fixture_configuration.py::test_worker_replaces_and_restores_an_inherited_suite_config_home",
        )
    ),
    *(
        MarkerEntry(target, "posix_only", _SWEEP_SH_SCRIPT)
        for target in (
            "tests/test_conversation_browser.py::test_desktop_linux_delayed_opener_failure",
            "tests/test_model_catalog_store.py::test_binary_identity_resolves_a_bare_name_through_path",
        )
    ),
    *(
        MarkerEntry(target, "posix_only", _SWEEP_REFUSED_CONNECT)
        for target in ("tests/test_conversation_browser.py::test_desktop_requires_acknowledgment",)
    ),
    *(
        MarkerEntry(target, "posix_only", _POSIX_PATH_LITERALS)
        for target in (
            "tests/test_goose_native_bridge.py::test_capture_goose_pane_distinguishes_missing_dead_and_empty",
            "tests/test_goose_native_bridge.py::test_inject_fails_fast_when_the_tui_exited",
            "tests/test_goose_native_bridge.py::test_inject_gives_up_waiting_for_render_after_the_commit_timeout",
            "tests/test_goose_native_bridge.py::test_inject_interrupt_sends_escape",
            "tests/test_goose_native_bridge.py::test_inject_pastes_content_then_submits_with_one_enter",
            "tests/test_goose_native_bridge.py::test_inject_removes_the_paste_file_when_tmux_fails",
            "tests/test_goose_native_bridge.py::test_inject_submits_blind_when_content_has_no_usable_needle",
            "tests/test_goose_native_bridge.py::test_inject_waits_for_the_paste_to_render_before_enter",
            "tests/test_goose_native_bridge.py::test_kill_session_kills_the_tmux_session",
            "tests/test_goose_native_bridge.py::test_send_goose_pane_keys_forwards_each_key",
            "tests/test_goose_native_bridge.py::test_wait_for_tmux_info_polls_until_advertised",
            "tests/test_goose_native_bridge.py::test_write_and_read_tmux_target_round_trip",
            "tests/test_hermes_native.py::test_launched_terminal_from_payload_decodes_tmux_metadata",
            "tests/test_hermes_native_bridge.py::test_write_then_read_tmux_target_roundtrip",
            "tests/test_native_wrappers_shared.py::test_attach_direct_tmux_runs_tmux_without_nested_env",
            "tests/test_opencode_native_provider.py::test_build_omnigent_mcp_server_points_serve_mcp_at_bridge_dir",
            "tests/test_process_logging.py::test_process_log_reference_names_this_process_log_file",
            "tests/test_qwen_native_forwarder.py::test_inject_interrupt_sends_escape",
            "tests/test_qwen_native_forwarder.py::test_kill_session_kills_target",
            "tests/test_qwen_native_forwarder.py::test_tmux_target_round_trip",
        )
    ),
    *(
        MarkerEntry(target, "posix_only", _SWEEP_KIRO_GATED)
        for target in (
            "tests/test_harness_readiness.py::test_kiro_native_harnesses_gate_on_kiro_cli",
        )
    ),
    *(
        MarkerEntry(target, "posix_only", _SWEEP_WINDOWS_SHELLS)
        for target in (
            "tests/test_hermes_native.py::test_materialize_agent_spec_is_terminal_first_hermes_native",
            "tests/test_opencode_native.py::test_materialize_spec_defaults_no_model",
        )
    ),
    *(
        MarkerEntry(target, "posix_only", _HOME_ONLY)
        for target in (
            "tests/test_install_ledger.py::test_deep_backfill_observes_external_config_and_launch_agents",
            "tests/test_native_codex_provider.py::test_ambient_builtin_provider_routes_without_login",
            "tests/test_native_codex_provider.py::test_ambient_openai_selection_still_marks_login_required",
            "tests/test_native_codex_provider.py::test_config_provider_shadowed_by_nondefault_explicit_entry_still_pins",
            "tests/test_native_codex_provider.py::test_explicit_legacy_profile_table_routes_without_login",
            "tests/test_native_codex_provider.py::test_explicit_profile_selecting_builtin_routes_without_login",
            "tests/test_native_codex_provider.py::test_explicit_profile_selecting_openai_overrides_ambient_builtin[False]",
            "tests/test_native_codex_provider.py::test_malformed_profile_selector_defers_to_launch_arg_validation",
            "tests/test_native_codex_provider.py::test_no_provider_and_no_codex_login_marks_login_required",
            "tests/test_native_codex_provider.py::test_resolve_native_codex_launch_subscription_no_login_falls_through_to_key",
            "tests/test_native_codex_provider.py::test_resolve_native_codex_launch_undismissed_config_provider_routes_via_pin",
            "tests/test_native_codex_provider.py::test_shadowed_config_detection_uses_active_profile_provider",
            "tests/test_native_codex_provider.py::test_unknown_profile_does_not_pin_ambient_builtin",
            "tests/test_opencode_native_provider.py::test_managed_connect_opencode_config_is_v2",
            "tests/test_qwen_native_forwarder.py::test_qwen_session_recording_exists_is_workspace_scoped",
            "tests/test_qwen_native_forwarder.py::test_qwen_session_recording_path_is_workspace_scoped",
            "tests/test_session_import.py::test_codex_discovery_includes_configured_and_private_homes",
            "tests/test_session_import.py::test_codex_discovery_skips_unreadable_private_bridge",
            "tests/test_session_import.py::test_codex_private_discovery_uses_producer_bridge_root",
            "tests/test_session_import.py::test_list_recent_codex_sessions_excludes_non_interactive_sources",
            "tests/test_session_import.py::test_list_recent_codex_sessions_includes_archived_and_deduplicates",
            "tests/test_session_import.py::test_list_recent_codex_sessions_lists_a_reverted_thread_once",
            "tests/test_session_import.py::test_list_recent_codex_sessions_uses_the_id_the_loader_resolves",
            "tests/test_session_import.py::test_list_recent_kiro_sessions_requires_metadata",
            "tests/test_session_import.py::test_load_codex_session_reads_a_private_fork_whose_base_is_in_another_home",
        )
    ),
    *(
        MarkerEntry(target, "posix_only", _SWEEP_POSIX_ABSOLUTE)
        for target in (
            "tests/test_kiro_native_permissions.py::test_write_permission_matches_recorded_path_before_delivering[accept-/workspace/kiro-approval-check.txt-True-keys0]",
            "tests/test_kiro_native_permissions.py::test_write_permission_matches_recorded_path_before_delivering[decline-/workspace/kiro-approval-check.txt-True-keys1]",
            "tests/test_opencode_native_state.py::test_conflicting_write_keeps_original",
            "tests/test_opencode_native_state.py::test_path_hashes_conversation_id",
            "tests/test_opencode_native_state.py::test_write_and_read_round_trips",
        )
    ),
    *(
        MarkerEntry(target, "posix_only", _SWEEP_CRLF)
        for target in (
            "tests/test_kiro_native_session_forwarder.py::test_read_new_kiro_messages_holds_offset_at_partial_trailing_line",
            "tests/test_workspace_fs.py::test_diff_returns_before_and_after_for_modified_file",
            "tests/test_workspace_fs.py::test_read_text_file_has_no_agent_line_cap",
            "tests/test_workspace_fs.py::test_read_text_file_returns_utf8_content",
        )
    ),
    *(
        MarkerEntry(target, "posix_only", _SWEEP_PLAIN_AB)
        for target in (
            "tests/test_local_server_helper.py::test_host_failed_readiness_reaps_child_and_retains_isolated_diagnostics",
        )
    ),
    *(
        MarkerEntry(target, "posix_only", _SWEEP_PATH_ONLY_ENV)
        for target in (
            "tests/test_local_server_helper.py::test_stack_startup_failure_closes_started_processes[runner-False]",
        )
    ),
    *(
        MarkerEntry(target, "posix_only", _SWEEP_O_NONBLOCK)
        for target in (
            "tests/test_mcp_disabled_servers_coverage.py::test_native_failure_metadata_is_bounded_and_excludes_private_values[at-limit-parsed]",
            "tests/test_mcp_disabled_servers_coverage.py::test_native_failure_metadata_is_bounded_and_excludes_private_values[malformed-unreadable_or_invalid]",
            "tests/test_mcp_disabled_servers_coverage.py::test_native_failure_metadata_is_bounded_and_excludes_private_values[missing-envelope-parsed]",
            "tests/test_mcp_disabled_servers_coverage.py::test_native_failure_metadata_is_bounded_and_excludes_private_values[nondict-servers-parsed]",
            "tests/test_mcp_disabled_servers_coverage.py::test_native_failure_metadata_is_bounded_and_excludes_private_values[nonobject-envelope-parsed]",
            "tests/test_mcp_disabled_servers_coverage.py::test_native_failure_metadata_is_bounded_and_excludes_private_values[ordinary-parsed]",
            "tests/test_mcp_disabled_servers_coverage.py::test_native_failure_metadata_is_bounded_and_excludes_private_values[oversize-oversized]",
            "tests/test_mcp_disabled_servers_coverage.py::test_native_failure_traceback_and_junit_exclude_request_bodies[timeout-strict]",
            "tests/test_mcp_disabled_servers_coverage.py::test_native_failure_traceback_and_junit_exclude_request_bodies[timeout-switch]",
        )
    ),
    *(
        MarkerEntry(target, "posix_only", _SWEEP_JSON_BACKSLASH)
        for target in (
            "tests/test_model_catalog.py::test_sdk_workers_read_only_the_catalog_of_the_cli_they_launch[claude-probe-command]",
            "tests/test_model_catalog.py::test_sdk_workers_read_only_the_catalog_of_the_cli_they_launch[codex-native-command]",
            "tests/test_model_catalog.py::test_sdk_workers_read_only_the_catalog_of_the_cli_they_launch[codex-sdk-command]",
        )
    ),
    *(
        MarkerEntry(target, "posix_only", _SWEEP_PID_RANGE)
        for target in (
            "tests/test_native_bridge_common.py::test_prune_ignores_non_dir_entries_and_bad_markers[out-of-range]",
        )
    ),
    *(
        MarkerEntry(target, "posix_only", _SWEEP_GH_CONFIG)
        for target in (
            "tests/test_opencode_native_app_server.py::test_filtered_server_env_keeps_host_gh_login_visible[home_config]",
        )
    ),
    *(
        MarkerEntry(target, "posix_only", _SWEEP_REPRO_ENV)
        for target in (
            "tests/test_repro_doctor.py::test_tool_availability_is_refreshed_after_install",
            "tests/test_repro_doctor.py::test_undecodable_command_output_is_unknown",
            "tests/test_repro_environment.py::test_relay_preserves_response_after_client_half_close",
            "tests/test_repro_environment.py::test_relay_shutdown_closes_an_open_stream",
            "tests/test_repro_environment.py::test_relays_streams_and_reconnects_without_restarting_service",
            "tests/test_repro_environment.py::test_stop_during_startup_is_successful_cancellation",
            "tests/test_repro_environment.py::test_supervisor_terminates_children_when_relay_cleanup_fails",
            "tests/test_repro_execution.py::test_exception_after_spawn_terminates_and_reaps_child",
            "tests/test_repro_execution.py::test_group_wait_failure_preserves_command_result",
            "tests/test_repro_execution.py::test_interrupted_command_remains_incomplete",
            "tests/test_repro_execution.py::test_live_descendant_output_is_not_hashed",
            "tests/test_repro_execution.py::test_oversized_output_line_is_omitted_without_losing_following_lines",
            "tests/test_repro_execution.py::test_startup_signal_is_recorded_and_delivered_once",
        )
    ),
    *(
        MarkerEntry(target, "posix_only", _SWEEP_RESILIENCE_LAB)
        for target in (
            "tests/test_resilience_lab.py::test_failure_report_projects_and_caps_runner_status_publications[False]",
            "tests/test_resilience_lab.py::test_frozen_skips_unreaped_child_and_resumes_parent",
            "tests/test_resilience_lab.py::test_status_log_tail_rejects_an_ancestor_swapped_before_open",
            "tests/test_resilience_lab.py::test_status_publications_bound_log_reads",
            "tests/test_resilience_lab.py::test_status_publications_include_bounded_history_before_completion",
            "tests/test_resilience_lab.py::test_status_publications_reject_linked_or_nonregular_logs",
        )
    ),
    *(
        MarkerEntry(target, "posix_only", _SWEEP_INVALID_NAME)
        for target in (
            "tests/test_session_import.py::test_load_codex_session_reads_rollout_named_by_threads_rollout_path[codex?query]",
        )
    ),
    *(
        MarkerEntry(target, "posix_only", _SWEEP_POSIX_UNINSTALLER)
        for target in ("tests/test_uninstall_oss.py",)
    ),
    *(
        MarkerEntry(target, "posix_only", _SWEEP_NON_UTF8_NAME)
        for target in (
            "tests/test_workspace_fs.py::test_list_directory_skips_a_non_utf8_name_and_pages_past_it",
        )
    ),
)
# Windows sweep: inner (Claude SDK executor)
_SDK_EXECUTOR = "tests/inner/test_claude_sdk_executor.py::"
MARKER_ENTRIES = (
    *MARKER_ENTRIES,
    MarkerEntry(
        f"{_SDK_EXECUTOR}test_resolve_sandbox_cwd_roots_relative_at_runner_workspace",
        "posix_only",
        "chdirs to the POSIX path /tmp, which exists on Windows only when \\tmp happens to exist "
        "on the current drive",
    ),
    MarkerEntry(
        "tests/terminals/test_pane_reaper.py::test_loop_reaps_idle_pane",
        "posix_only",
        "asyncio fires the 0.01 s sleeps at once under Windows' 15.6 ms clock tick, so the "
        "test's one-second wait and every scan see the same monotonic time and nothing "
        "ever counts as idle",
    ),
)


# Windows sweep: harnesses, runtime and small folders
_HM_AGY = (
    "native antigravity is refused on Windows (windows_harness_gate); drives its POSIX launch"
)
_HM_KIMI = "native kimi is refused on Windows (windows_harness_gate)"
_HM_REFUSED = "starts a native harness that Windows refuses (windows_harness_gate)"
_HM_NO_SYSTEMROOT = (
    "starts Python with an environment lacking SYSTEMROOT; asyncio then cannot load Winsock"
)
_HM_PIPE_SELECT = "its stdio helper select()s on a pipe; Windows select() takes only sockets"
_HM_BARE_BASH = "runs bare `bash`, which Windows resolves to the System32 WSL launcher before PATH"
_HM_WRITE_CRLF = "writes LF text with write_text, which Windows writes as CRLF"
_HM_CHILD_CRLF = "compares a text-mode child's stdout bytes with LF; Windows prints CRLF"
_HM_TOML_PATH = "writes a Windows path unescaped into a TOML basic string"
_HM_JSON_PATH = (
    "builds JSON around a Windows path with an f-string; backslashes are invalid escapes"
)
_HM_TMP_UNDER_HOME = (
    "expects the full temp path; Windows temp sits under the profile, shown as ~/..."
)
_HM_POSIX_SCRIPT = "launches a shebang script as the app server; Windows cannot execute it"
_HM_CMD_SHELL = "Windows runs the provider auth command through cmd.exe /c, not sh -c"
_HM_HOOK_DIALECT = "Windows Codex hooks name the PowerShell tool, not Bash (windows_hook_dialect)"
_HM_COPILOT_GATEWAY = "Copilot through the Databricks gateway is refused on Windows by design"
_HM_NO_FIFO = "creates a FIFO with os.mkfifo, which Windows lacks"
_HM_NO_SIGKILL = "sends signal.SIGKILL, which Windows lacks"

MARKER_ENTRIES = (
    *MARKER_ENTRIES,
    # Native harnesses refused on Windows.
    *(
        MarkerEntry(f"tests/harnesses/antigravity_native/{path}", "posix_only", _HM_AGY)
        for path in (
            "test_antigravity_native.py::"
            "test_launch_and_record_advertises_tmux_target_when_pane_exposed",
            "test_antigravity_native_bridge.py",
            "test_antigravity_native_credentials.py::"
            "test_agy_cli_reports_invalid_credentials_without_crash_reporting",
            "test_antigravity_native_credentials.py::"
            "test_cli_and_readiness_handle_malformed_databricks_profile",
            "test_antigravity_native_gateway.py::"
            "test_selected_cli_oauth_profile_reaches_cli_with_isolated_environment",
            "test_antigravity_native_gateway.py::"
            "test_supervisor_closes_gateway_when_real_child_exits",
            "test_antigravity_native_launch.py::TestAgyBinaryPath::test_error_mentions_fallback_path",
            "test_antigravity_native_rpc.py",
        )
    ),
    *(
        MarkerEntry(f"tests/{path}", "posix_only", _HM_REFUSED)
        for path in (
            "test_cursor_native_bridge.py::TestHooksConfig",
            "inner/test_cursor_native_executor.py::TestBridge::"
            "test_cursor_project_key_matches_cursor_workspace_state",
            "inner/test_cursor_native_executor.py::TestBridge::"
            "test_enable_mcp_for_workspace_removes_disabled_entry",
            "test_kimi_native_credentials.py",
            "test_kiro_native.py::test_run_kiro_native_materializes_spec_and_delegates",
            "test_kiro_native.py::test_run_kiro_native_requires_server",
            *(
                f"test_native_wrappers_shared.py::{name}[{harness}]"
                for name in (
                    "test_run_native_accepts_the_deprecated_args_alias",
                    "test_run_native_checks_tmux_before_anything_else",
                    "test_run_native_generates_spec_and_delegates",
                    "test_run_native_requires_a_server",
                )
                for harness in ("goose", "kimi")
            ),
            *(
                "runner/test_app_sessions_native_terminal_routing.py::"
                f"test_ensure_terminal_route_recreates_dead_registered_pane[antigravity-{case}]"
                for case in ("False", "True", "fetch-failure", "fetch-recovery")
            ),
            *(
                f"runner/test_app_sessions_native_workflow_init.py::test_ensure_native_terminal_{name}"
                for name in (
                    "creates_when_absent",
                    "builder_error_returns_500",
                    "missing_workspace_returns_410_without_stack",
                    "rate_limited_returns_429_without_stack",
                )
            ),
            *(
                "runner/test_app_sessions_native_workflow_init.py::"
                "test_launch_adapters_forward_expected_kwarg_subset"
                f"[{name}-native-_auto_create_{name}_terminal-expected_kwargs{index}]"
                for index, name in (
                    (1, "cursor"),
                    (2, "kiro"),
                    (3, "goose"),
                    (4, "hermes"),
                    (6, "devin"),
                    (7, "kimi"),
                )
            ),
        )
    ),
    *(
        MarkerEntry(path, "posix_only", _HM_NO_SYSTEMROOT)
        for path in (
            "tests/harnesses/antigravity_native/test_antigravity_native_auth_helper_imports.py::"
            "test_auth_helper_does_not_import_model_catalog",
            "tests/harnesses/antigravity_native/test_antigravity_native_gateway.py::"
            "test_supervisor_uses_installed_packages_from_workspace",
            "tests/test_cursor_native_usage.py::TestRecordUsageCli::test_module_main_entrypoint",
        )
    ),
    MarkerEntry(
        "tests/test_kimi_native_forwarder.py::TestForwardLoopEdges::test_replayed_turn_edge_is_deduped",
        "posix_only",
        _HM_KIMI,
    ),
    MarkerEntry(
        "tests/test_devin_native.py::TestAgentRule::test_a_home_workspace_refuses_the_rule",
        "posix_only",
        _HOME_ONLY,
    ),
    MarkerEntry(
        "tests/test_devin_native.py::TestLaunchArgs::test_always_passes_config_and_export",
        "posix_only",
        _POSIX_PATH_LITERALS,
    ),
    # Codex native.
    *(
        MarkerEntry(f"tests/harnesses/codex_native/{path}", "posix_only", _POSIX_PATH_LITERALS)
        for path in (
            "app_server/test_launch_config.py::test_build_codex_native_server_owns_add_dir_roots",
            "app_server/test_router_hooks.py::test_trust_step_covers_router_hooks_when_routing_armed",
            "app_server/test_router_hooks.py::"
            "test_trust_step_trusts_user_hooks_only_when_trust_all_enabled",
            "test_codex_native_launch_args.py::"
            "test_profile_materialization_preserves_layers_and_private_edits",
            "test_codex_native_launch_args.py::test_remote_resume_add_dir_preserves_configured_roots",
            "test_codex_native_launch_args.py::test_fresh_remote_tui_leaves_add_dir_to_the_app_server",
            # "/repo" is not an absolute path on Windows.
            "test_codex_native_state.py::test_write_and_read_launch_state_round_trips",
            "test_codex_native_state.py::test_launch_state_path_hashes_conversation_id",
            "test_codex_native_state.py::test_conflicting_launch_state_write_keeps_original",
        )
    ),
    *(
        MarkerEntry(f"tests/harnesses/codex_native/{path}", "posix_only", _MODE_BITS)
        for path in (
            "app_server/test_mcp_config.py::test_mcp_refresh_atomically_replaces_private_symlink",
            "app_server/test_mcp_config.py::test_start_writes_fresh_mcp_config_without_leading_blanks",
            "test_codex_native_launch_args.py::test_profile_update_recovers_after_interrupted_write",
            "test_mcp_bridge_startup_trace.py::"
            "test_entry_point_traces_only_enabled_phases_without_payloads",
        )
    ),
    *(
        MarkerEntry(f"tests/harnesses/codex_native/{path}", "posix_only", _CN_RESUME_HINT)
        for path in (
            "test_codex_native.py::test_local_run_prints_resume_hint_after_attach",
            "test_codex_native.py::test_local_run_resume_hint_follows_native_new_rotation",
            "session/test_local_sessions.py::test_local_run_prints_resume_hint_after_attach",
            "session/test_local_sessions.py::test_local_run_resume_hint_follows_native_new_rotation",
        )
    ),
    *(
        MarkerEntry(f"tests/harnesses/codex_native/{path}", "posix_only", _HM_CHILD_CRLF)
        for path in (
            "test_codex_native_app_server_stderr.py::test_stderr_draining_keeps_child_responsive",
            "test_codex_native_continuous_diagnostics.py::"
            "test_blocked_exporter_does_not_block_child_or_shutdown",
        )
    ),
    *(
        MarkerEntry(f"tests/harnesses/codex_native/{path}", "posix_only", _HOME_ONLY)
        for path in (
            "test_codex_native_launch_args.py::"
            "test_codex_paths_expand_home_without_resolving_symlinks",
            "test_skill_discovery.py::test_menu_matches_codex_repo_skill_precedence",
        )
    ),
    MarkerEntry(
        "tests/harnesses/codex_native/app_server/test_session_profiles.py::"
        "test_native_codex_materializes_provider_auth_for_app_server_and_tui",
        "posix_only",
        _HM_CMD_SHELL,
    ),
    MarkerEntry(
        "tests/harnesses/codex_native/app_server/test_startup.py::"
        "test_start_recovers_a_preinitialization_failure_on_the_same_transport",
        "posix_only",
        _HM_POSIX_SCRIPT,
    ),
    MarkerEntry(
        "tests/harnesses/codex_native/app_server/test_startup.py::"
        "test_wait_until_ready_names_a_missing_model_provider",
        "posix_only",
        _HM_TMP_UNDER_HOME,
    ),
    MarkerEntry(
        "tests/harnesses/codex_native/forwarder/test_turn_errors.py::"
        "test_error_during_compaction_reports_the_previous_model_it_ran_on",
        "posix_only",
        _HM_TOML_PATH,
    ),
    MarkerEntry(
        "tests/harnesses/codex_native/test_codex_native_hook.py::"
        "test_no_policy_allow_lets_installed_command_answer_in_shell",
        "posix_only",
        _HOOK_SH,
    ),
    MarkerEntry(
        "tests/harnesses/codex_native/test_codex_native_hook.py::"
        "test_pre_tool_use_converts_posts_and_returns_deny",
        "posix_only",
        _HM_HOOK_DIALECT,
    ),
    # Runtime.
    *(
        MarkerEntry(
            f"tests/runtime/test_claude_credential_provenance.py::{name}", "posix_only", _HOME_ONLY
        )
        for name in (
            "test_terminal_model_access_uses_parent_settings_only_without_explicit_gateway",
            "test_user_settings_helper_cannot_select_saved_oauth_for_custom_gateway",
        )
    ),
    *(
        MarkerEntry(
            f"tests/runtime/test_copilot_spawn_env.py::{name}", "posix_only", _HM_COPILOT_GATEWAY
        )
        for name in (
            "test_default_databricks_provider_routes_no_auth_session",
            "test_setup_databricks_choice_outranks_stored_github_token",
        )
    ),
    MarkerEntry(
        "tests/runtime/test_goose_spawn_env.py::test_spawn_env_sets_bridge_dir_and_ansi_theme",
        "posix_only",
        _POSIX_PATH_LITERALS,
    ),
    MarkerEntry(
        "tests/runtime/test_kiro_spawn_env.py::test_spawn_env_sets_only_the_bridge_dir",
        "posix_only",
        _POSIX_PATH_LITERALS,
    ),
    MarkerEntry(
        "tests/runtime/test_kiro_spawn_env.py::test_spawn_env_creates_bridge_dir_with_0700",
        "posix_only",
        _MODE_BITS,
    ),
    MarkerEntry(
        "tests/runtime/test_inference_routing.py::"
        "test_saved_runner_config_keeps_old_route_after_host_profile_edit",
        "posix_only",
        _MODE_BITS,
    ),
    MarkerEntry(
        "tests/runtime/test_filesystem_registry.py::"
        "test_git_untracked_lines_never_read_through_links_or_fifos",
        "posix_only",
        _HM_NO_FIFO,
    ),
    MarkerEntry(
        "tests/runtime/test_filesystem_registry.py::test_git_untracked_lines_stop_at_the_caps",
        "posix_only",
        _HM_WRITE_CRLF,
    ),
    MarkerEntry(
        "tests/runtime/test_filesystem_registry.py::"
        "test_multi_repo_routing_follows_what_the_latest_listing_found",
        "posix_only",
        "rewrites a worktree .git file with write_text; Git for Windows marks it hidden, "
        "which write_text cannot open",
    ),
    MarkerEntry(
        "tests/runtime/test_filesystem_registry.py::"
        "test_multi_repo_parent_preserves_head_changes_and_recovers_without_hooks",
        "posix_only",
        "reuses one request reader across the scenario; Windows git calls outlast its "
        "eight-second per-request budget",
    ),
    *(
        MarkerEntry(
            f"tests/runtime/test_provider_spawn_env_ambient_isolation.py::{name}",
            "posix_only",
            "its injected run sets sys.platform to darwin inside a Windows pytest process",
        )
        for name in (
            "test_affected_tests_isolate_claude_keychain",
            "test_affected_tests_isolate_live_ollama",
        )
    ),
    # Spec.
    MarkerEntry(
        "tests/spec/test_parser.py::test_discover_host_skills_skips_unreadable_skill_file",
        "posix_only",
        _MODE_BITS,
    ),
    MarkerEntry(
        "tests/spec/test_skill_sources.py::test_plugin_command_over_size_limit_is_skipped",
        "posix_only",
        f"{_HM_WRITE_CRLF}, pushing the at-limit command over 1 MiB",
    ),
    MarkerEntry(
        "tests/spec/test_skill_sources.py::"
        "test_plugin_manifest_command_path_outside_plugin_is_skipped",
        "posix_only",
        _POSIX_PATH_LITERALS,
    ),
    # Testing helpers.
    MarkerEntry("tests/testing/test_process_reaper.py", "posix_only", _HM_PIPE_SELECT),
    MarkerEntry(
        "tests/testing/test_mcp_e2e_cleanup.py::"
        "test_mcp_cleanup_only_signals_its_own_runtime[True-True]",
        "posix_only",
        "assumes one process per Popen of sys.executable; a Windows venv launcher starts "
        "the base interpreter as a second, matching process",
    ),
    MarkerEntry(
        "tests/llms/test_usage_observer.py::test_records_survive_sigkill",
        "posix_only",
        _HM_NO_SIGKILL,
    ),
    # Small folders.
    *(
        MarkerEntry(path, "posix_only", _HM_BARE_BASH)
        for path in (
            "tests/benchmarks/test_ui_workflow.py::test_benchmark_command_selects_comparison_mode",
            "tests/benchmarks/test_ui_workflow.py::test_baseline_is_first_parent_of_shallow_test_merge",
            "tests/deploy/test_databricks_build_script.py::"
            "test_build_script_propagates_api_only_mode_to_wheel_builds",
        )
    ),
    MarkerEntry(
        "tests/benchmarks/test_benchmark_smoke.py::"
        "test_teardown_kills_terminals_under_the_bench_tmpdir",
        "posix_only",
        "the benchmark teardown finds tmux servers by socket file; psmux creates none",
    ),
    *(
        MarkerEntry(
            f"tests/dev/lint/test_lint_reference_policy.py::test_staged_only_and_existing_lines[{sep}]",
            "posix_only",
            f"{_HM_WRITE_CRLF}; with Git for Windows' core.autocrlf a control character "
            "stops the conversion, so git reports every line as added",
        )
        # Node ids show the separators ASCII-escaped.
        for sep in (r"\r", r"\x0b", r"\x1c", r"\x1d", r"\x1e")
    ),
    MarkerEntry(
        "tests/extensions/test_assets.py::test_parses_only_existing_absolute_development_roots",
        "posix_only",
        _HM_JSON_PATH,
    ),
    MarkerEntry(
        "tests/extensions/test_cli.py::test_extensions_doctor_honors_development_override",
        "posix_only",
        _HM_JSON_PATH,
    ),
    MarkerEntry(
        "tests/sandbox/test_sandbox.py::"
        "test_default_sandbox_for_platform_raises_on_unsupported_platform",
        "posix_only",
        "Windows has the fork's windows_jobobject sandbox backend",
    ),
    MarkerEntry(
        "tests/spaces/test_space_user_folders.py::"
        "test_a_viewer_reaches_no_ones_drafts_or_space_session",
        "posix_only",
        _POSIX_PATH_LITERALS,
    ),
    MarkerEntry(
        "tests/spaces/test_space_templates.py::"
        "test_drafts_stay_in_the_uploaders_own_folder_until_published",
        "posix_only",
        _POSIX_PATH_LITERALS,
    ),
    MarkerEntry(
        "tests/stores/test_account_revocation.py::"
        "test_with_spaces_off_deleting_an_account_only_notes_its_spaces_cleanup",
        "posix_only",
        "expects the .locks file to remain; filelock deletes it on release on Windows",
    ),
    MarkerEntry(
        "tests/stores/test_project_store.py::test_delete_factory_project_keeps_default_sql",
        "skip",
        "the fork unfiles a deleted project's conversations first "
        "(tests/stores/test_fork_project_delete_unfiles.py)",
    ),
)


@pytest.fixture(autouse=True)
def _hide_real_user_skills_from_host_walk(monkeypatch: pytest.MonkeyPatch) -> None:
    """Extend ``_hide_real_user_skills`` to the parser's own copy used by the host-skill walk."""
    from omnigent.spec import parser

    discover = parser._discover_skills

    def discover_skipping_real_home(skills_dir: Path, *args: object, **kwargs: object) -> list:
        if skills_dir.resolve() in _REAL_HOME_SKILL_DIRS:
            return []
        return discover(skills_dir, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(parser, "_discover_skills", discover_skipping_real_home)


# Windows sweep: runner
_R = "tests/runner/"
_R_HOME_LOG = (
    "expects the full runner log path; pytest's temp dir lies under the Windows user "
    "profile, so the runner names it home-relative (~/...)"
)
_R_NATIVE_PASTE = (
    "native harness refused on Windows by design: its input paste uses an untargeted "
    "tmux load-buffer that psmux could deliver to the wrong pane"
)
_R_STAGING = "terminal file staging is refused on Windows by design (unsupported_platform)"
_R_TMUX_BUILDER = (
    "drives the tmux terminal builder with a linux_bwrap policy; Windows creates terminals "
    f"through psmux, and {_W082_MODEL_ACCESS}"
)
_R_CRLF_FIXTURE = "writes its LF fixture with write_text, which adds CR on Windows"
_R_CHECKOUTS = (
    f"{_R}test_session_prs.py::test_shell_calls_infer_the_pr_of_each_checkout_they_ran_git_in"
)

MARKER_ENTRIES = (
    *MARKER_ENTRIES,
    # Native Windows paths are covered by tests/runner/test_session_prs_fork.py.
    *(
        MarkerEntry(f"{_R_CHECKOUTS}[{case}]", "posix_only", _POSIX_PATH_LITERALS)
        for case in (
            "ampersand-redirect-keeps-the-cd",
            "bash-pipe-ampersand-does-not-restore-the-directory",
            "chained-or-cd-stays-linear",
            "codex-workdir",
            "eight-possible-directories-are-tracked",
            "escaped-eval-stays-in-this-shell",
            "escaped-greater-then-ampersand-is-a-separator",
            "escaped-greater-then-pipe-is-a-separator",
            "escaped-quote-inside-an-array-keeps-the-cd",
            "eval-cd-stays-in-this-shell",
            "exit-in-an-unexecuted-branch-does-not-end-tracking",
            "git-dash-C",
            "noclobber-redirect-keeps-the-cd",
            "or-exit-fallback-keeps-the-cd-directory",
            "or-exit-then-and-keeps-the-success-path",
            "or-fallback-that-continues-may-run-in-either-directory",
            "pipeline-after-a-redirect-keeps-the-cd",
            "quoted-eval-stays-in-this-shell",
            "relative-cd",
            "stream-redirect-before-and-keeps-the-cd",
            "stream-redirect-in-a-command-keeps-the-cd",
            "subshell-cd-applies-inside-the-subshell",
        )
    ),
    *(
        MarkerEntry(f"{_R}{target}", "posix_only", _POSIX_PATH_LITERALS)
        for target in (
            "test_app_spec_workdir_paths.py::test_absolute_path_left_untouched",
            "test_codex_startup_telemetry.py::"
            "test_codex_exit_watch_decision[True-True-/tmp/t/tmux.sock-True-None]",
            "test_filesystem_path_isolation_e2e.py::"
            "test_absolute_path_served_when_the_environment_is_unconfined",
        )
    ),
    *(
        MarkerEntry(f"{_R}{target}", "posix_only", _MODE_BITS)
        for target in (
            "test_session_prs.py::test_independent_repos_and_restart",
            "test_session_prs_rollback.py::test_legacy_file_contains_only_github",
            "test_runner_filesystem_hardening.py::test_session_workspace_created_with_0700",
            "test_runner_filesystem_hardening.py::test_per_session_workspace_has_0700_permissions",
            "test_background_session_title.py::test_codex_native_title_uses_ephemeral_tool_free_exec",
            "test_chrome_browser_state.py::test_round_trip_keeps_every_field",
            # The Windows DACL is covered by tests/runner/test_subagent_routing_fork.py.
            "test_subagent_router_launch.py::"
            "test_advertisement_is_written_owner_only_with_no_leftover_temp",
            "test_app_sessions_native_terminals_autocreate.py::"
            "test_native_policy_hook_setup_keeps_tunnel_pings_responsive",
        )
    ),
    *(
        MarkerEntry(f"{_R}{target}", "posix_only", _R_HOME_LOG)
        for target in (
            "test_enforce_sandbox_gate.py::"
            "test_agent_revision_with_unevaluable_start_policy_blocks_dispatch",
            *(
                "test_enforce_sandbox_gate.py::test_session_init_checks_sandbox_before_spawn"
                f"[{case}]"
                for case in (
                    "codex-default-windows",
                    "codex-unsupported-type-type",
                    "antigravity-unsupported-type-type",
                    "antigravity-linux_bwrap-sandbox",
                )
            ),
            "test_app_session_init_cache_reset_race.py::"
            "test_lazy_metadata_policy_failure_is_structured_and_recovers",
            "test_app_sessions_native_terminals_autocreate.py::"
            "test_publish_native_terminal_start_error_emits_failed_status_only",
            *(
                f"test_runner_dispatch.py::{name}"
                for name in (
                    "test_client_safe_error_detail_preserves_configuration_repairs",
                    "test_runner_background_spawn_failed_reaches_subscribers_with_detail",
                    "test_runner_failed_status_carries_setup_error_message",
                    "test_runner_post_refuses_message_when_history_load_lacks_credentials",
                    "test_runner_post_releases_turn_when_spec_resolution_fails",
                    "test_runner_stream_spawn_failed_reaches_subscribers_with_detail",
                    "test_spec_resolve_error_detail_names_structured_cause",
                    "test_spec_resolve_error_detail_relays_credential_remedy",
                )
            ),
        )
    ),
    *(
        MarkerEntry(f"{_R}{target}", "posix_only", _R_NATIVE_PASTE)
        for target in (
            "test_antigravity_credential_errors.py::"
            "test_saved_credentials_reach_runner_error_response",
            *(
                "test_app_sessions_native_terminals_autocreate.py::"
                f"test_create_session_antigravity_auto_create_guard_skips_rotation_targets[{case}]"
                for case in (
                    "fresh_session_creates",
                    "active_is_self_creates",
                    "dead_terminal_under_active_creates",
                )
            ),
            *(
                "test_app_sessions_native_terminals_autocreate.py::"
                f"test_native_launch_arms_resolve_agent_spec_for_terminal[{harness}]"
                for harness in ("goose", "hermes", "kiro")
            ),
            "test_cursor_native_interrupt_outcome.py::test_cursor_interrupt_delivers_actual_stop_outcome"
            "[completed-idle-VERDICT: 3 citations, all check out.-True]",
        )
    ),
    *(
        MarkerEntry(f"{_R}test_terminal_files.py::{name}", "posix_only", _R_STAGING)
        for name in (
            "test_says_its_terminal_takes_files_before_any_body",
            "test_stages_a_private_file_and_answers_its_path",
            "test_replaces_a_refused_character_the_server_let_through",
            "test_refuses_a_name_that_cant_be_staged[..-invalid_name]",
            "test_a_sandboxed_terminal_with_only_its_workspace_writable_is_refused",
            "test_a_sandboxed_terminal_stages_in_its_private_dir",
            "test_closing_the_terminal_removes_its_staged_files",
            "test_a_shell_that_exits_removes_its_staged_files",
            "test_a_transferred_terminal_keeps_its_staged_files_under_the_new_session",
            "test_the_sweep_keeps_live_terminals_and_removes_the_rest",
            "test_a_terminal_moved_during_the_write_loses_only_that_file",
        )
    ),
    *(
        MarkerEntry(f"{_R}test_claude_terminal_model_access.py::{name}", "posix_only", reason)
        for name, reason in (
            *(
                (name, _R_TMUX_BUILDER)
                for name in (
                    "test_rest_terminal_cold_harness_override_keeps_bundle_and_credentials_private",
                    "test_rest_terminal_effective_harness_controls_model_access",
                    "test_rest_terminal_omitted_sandbox_uses_platform_default_and_model_access",
                    "test_rest_terminal_own_policy_follows_effective_harness_for_bundle_grants",
                    "test_rest_terminal_safe_fork_copies_workspace_with_model_access",
                    "test_rest_terminal_safe_independent_policy_gets_automatic_model_access",
                    "test_rest_terminal_unsandboxed_fork_does_not_resolve_model_auth",
                    "test_rest_terminal_without_os_env_keeps_unsandboxed_default",
                    "test_terminal_tool_session_resolver_controls_harness_and_bundle",
                    "test_unresolved_session_spec_blocks_sdk_terminal_only[codex-native]",
                    *(
                        f"test_terminal_tool_without_resolver_rejects_only_sdk_containment[{case}]"
                        for case in (
                            "sdk-explicit-optout",
                            "sdk-call-optout",
                            "claude-native-default",
                            "codex-native-default",
                            "other-harness-explicit-sandbox",
                        )
                    ),
                )
            ),
        )
    ),
    *(
        MarkerEntry(
            f"{_R}test_app_sessions_native_events_lifecycle.py::{name}",
            "posix_only",
            _WINDOWS_CODEX_STOP,
        )
        for name in (
            "test_events_codex_native_interrupt_genuine_app_server_error_still_503[stop_session-response_error]",
            "test_events_codex_native_interrupt_genuine_app_server_error_still_503[stop_session-connect]",
            "test_events_codex_native_interrupt_genuine_app_server_error_still_503[stop_session-request]",
            "test_events_codex_native_interrupt_genuine_app_server_error_still_503[stop_session-close]",
            "test_events_codex_native_repeated_stop_after_completed_turn_stays_204",
            "test_events_codex_native_stop_after_completed_turn_is_noop_not_503[stop_session]",
            "test_events_codex_native_stop_clears_resolved_bridge_not_conv_default[stop_session]",
            *(
                "test_events_interrupt_on_codex_native_before_its_thread_cancels_the_held_turn"
                f"[{state}-stop_session]"
                for state in (
                    "idle-thread",
                    "mcp-starting",
                    "accepted-in-flight-labelled",
                )
            ),
        )
    ),
    *(
        MarkerEntry(f"{_R}{target}", "posix_only", _CN_HOOK_EXEC_FORM)
        for target in (
            "test_app_sessions_native_terminals_autocreate.py::"
            "test_auto_create_claude_terminal_registers_permission_hook",
            "test_app_sessions_native_terminals_autocreate.py::"
            "test_a_routed_claude_native_launch_keeps_the_spawn_gate_and_the_pin",
            "test_app_sessions_native_terminals_autocreate.py::"
            "test_an_auto_harness_launch_without_a_cost_control_stamp_is_still_routed",
        )
    ),
    *(
        MarkerEntry(f"{_R}{target}", "posix_only", _R_CRLF_FIXTURE)
        for target in (
            "test_azure_devops_provider.py::test_file_diff_reads_local_commits_with_git",
            "test_azure_devops_provider.py::test_file_diff_without_a_reference_diffs_the_checkout",
            "test_azure_devops_provider.py::"
            "test_pr_diff_fetches_the_pr_and_diffs_it_from_the_merge_base",
            "test_runner_dispatch.py::test_sys_session_create_bundle_mode_uploads_child_under_caller",
            "test_comment_relay.py::test_native_observer_uses_first_original_and_skips_git_reads[True]",
        )
    ),
    *(
        MarkerEntry(f"{_R}{target}", "posix_only", reason)
        for target, reason in (
            *(
                (
                    f"test_skills.py::{name}",
                    "pins Path.home only; pytest's temp dir lies under the Windows user profile, "
                    "so the workspace walk also finds the profile's .agents/skills",
                )
                for name in (
                    "test_invocation_available_skills_unions_workspace_and_bundle_host_skills",
                    "test_invocation_available_skills_native_shape_finds_workspace_skill",
                    "test_session_skills_cache_ttl_expiry_rediscovers",
                )
            ),
            (
                "test_session_resources.py::test_reset_state_rematerializes_env_from_new_agent_spec",
                "its agent spec requests a linux_bwrap sandbox, which is Linux-only",
            ),
            *(
                (
                    f"test_claude_os_callback_isolation.py::{name}",
                    "reads the callback config from an inherited pass_fds descriptor; Windows "
                    "passes it through a short-lived private file",
                )
                for name in (
                    "test_callback_keeps_synthetic_proxy_env_and_config_after_model_scrubbing",
                    "test_callback_spawn_has_private_env_protected_bundle_and_authenticated_relay",
                )
            ),
            (
                "test_app_sessions_native_terminals_autocreate.py::"
                "test_codex_tui_resume_omits_permission_overrides_for_configured_launch"
                "[preset_with_newer_wrapper]",
                "probes the Codex version through a #!/bin/sh wrapper script, which Windows "
                "cannot run",
            ),
            (
                "test_native_terminal_workspace_dir.py::test_removed_worktree_is_the_real_shape",
                "removes the process's current directory, which Windows refuses",
            ),
            (
                "test_background_work_reports.py::"
                "test_an_unanswered_report_gives_way_to_the_newest_value",
                "assumes a 10 ms request deadline outlasts 20 event-loop turns; the Windows "
                "monotonic clock advances in about 15.6 ms steps, so the deadline can pass first",
            ),
            (
                "test_runner_dispatch.py::"
                "test_runner_os_env_change_restoring_the_original_leaves_changes"
                "[line-endings-changed]",
                "expects an edit to rewrite an LF file with os.linesep; on Windows the edit "
                "keeps the file's LF endings, so the revert restores it exactly",
            ),
        )
    ),
)

# Windows sweep: host workspace service
_WORKSPACE_SERVICE = "tests/host/test_workspace_service.py::"
_WORKSPACE_FIFO = (
    "the workspace helper creates a FIFO with os.mkfifo, which Windows lacks; Windows stat "
    "and link refusals (.., a junction, C:name) are in tests/host/test_fork_workspace_windows.py"
)
MARKER_ENTRIES = (
    *MARKER_ENTRIES,
    *(
        MarkerEntry(f"{_WORKSPACE_SERVICE}{name}", "posix_only", _WORKSPACE_FIFO)
        for name in (
            "test_stat_path_describes_a_path_as_its_parents_listing_does",
            "test_stat_and_link_refusals_map_to_connect_codes",
            "test_read_link_text_returns_a_links_own_text_wherever_it_points",
        )
    ),
    MarkerEntry(
        f"{_WORKSPACE_SERVICE}test_list_directory_lists_plainly_where_git_cant_run",
        "posix_only",
        "simulates a host without process groups by deleting os.killpg, which Windows never "
        "has; the Windows runner owns Git through job objects instead",
    ),
)

# Windows sweep: terminals and server
_STAGING_REFUSED = (
    "terminal file staging is refused on Windows by design (unsupported_platform): it needs "
    "O_NOFOLLOW, directory-relative opens and POSIX owner modes"
)
_STAGING_POSIX_ATTRS = "patches POSIX os attributes (O_*, geteuid, fchmod) that Windows lacks"
_PSMUX_CHAINED_LAUNCH = (
    "starts its pane with `set-option ; new-session` on a fresh socket; psmux runs set-option "
    "before any server exists and fails (the product's psmux launch uses a config file)"
)
_UPSTREAM_TMUX_TERMINAL = (
    "launches an upstream tmux terminal, which Windows refuses; Windows runs the psmux backend"
)
_SHELL_INSPECTION = (
    "reads the pane shell's executable through /proc or libproc; Windows answers unknown by design"
)
_GIT_BASH_PWD = "runs Git Bash, whose pwd prints /tmp-style POSIX paths, not native separators"
_TERMINAL_FILES_REFUSED = (
    "the runner refuses terminal file staging on Windows at the probe (unsupported_platform)"
)
_REMOTE_PREP_SCRIPT = (
    "runs the remote Linux sandbox's workspace-prep shell script through local bash with "
    "Windows paths"
)
_SWEEP_SERVER_ROUTES = "tests/server/routes/"
MARKER_ENTRIES = (
    *MARKER_ENTRIES,
    *(
        MarkerEntry(
            f"tests/terminals/test_file_staging.py::{name}", "posix_only", _STAGING_REFUSED
        )
        for name in (
            "test_a_full_disk_while_making_a_level_refuses",
            "test_a_level_swapped_for_a_link_before_the_create_writes_nothing_outside",
            "test_a_sandboxed_terminal_stages_in_its_private_write_root",
            "test_a_sandboxed_terminal_without_a_safe_root_is_refused",
            "test_a_staging_dir_the_terminal_made_read_only_refuses_rather_than_raising",
            "test_a_terminals_own_writes_count_toward_its_quota_but_never_the_runners",
            "test_an_anchor_swapped_after_its_check_refuses_and_leaves_nothing",
            "test_an_unsandboxed_terminal_stages_in_the_data_dir",
            "test_case_fold_twins_land_in_their_own_drops",
            "test_discard_ignores_a_path_outside_the_terminals_staging",
            "test_discard_removes_one_drop_and_frees_its_quota",
            "test_quota_counts_only_the_layout",
            "test_refuses_a_file_over_the_cap",
            "test_refuses_a_lower_level_others_can_read",
            "test_refuses_a_name_that_cant_be_one_file",
            "test_refuses_a_shared_writable_anchor",
            "test_refuses_a_symlinked_anchor",
            "test_refuses_a_symlinked_lower_level",
            "test_refuses_past_the_runner_quota_across_terminals",
            "test_refuses_past_the_terminal_quota_rather_than_evicting",
            "test_refuses_when_the_name_appears_before_the_create",
            "test_removal_a_terminal_blocks_leaves_entries_and_logs_no_name",
            "test_removal_leaves_anything_deeper_than_the_layout",
            "test_removal_of_a_drop_dir_swapped_for_a_link_leaves_its_target",
            "test_removal_unlinks_a_swapped_in_link_and_never_follows_it",
            "test_remove_clears_the_terminal_and_keeps_others",
            "test_removes_a_partial_file_when_the_write_fails",
            "test_replaces_refused_characters_in_the_name",
            "test_stages_a_private_file_in_a_fresh_drop_dir",
            "test_sweep_keeps_a_terminal_another_runner_still_runs_until_stale",
            "test_sweep_removes_dead_terminals_and_stale_staging",
            "test_the_anchor_check_refuses_what_staging_would_and_creates_nothing",
            "test_the_runner_quota_frees_what_a_removed_terminal_staged",
            "test_the_same_name_twice_is_never_reused",
            "test_the_sweeper_sweeps_at_start_and_keeps_going",
        )
    ),
    *(
        MarkerEntry(
            f"tests/terminals/test_file_staging.py::{name}", "posix_only", _STAGING_POSIX_ATTRS
        )
        for name in (
            "test_refuses_where_any_posix_primitive_is_missing",
            "test_refuses_an_anchor_owned_by_someone_else",
        )
    ),
    *(
        MarkerEntry(
            f"tests/terminals/test_control_bridge.py::{name}", "posix_only", _PSMUX_CHAINED_LAUNCH
        )
        for name in (
            "test_close_after_client_disconnect_does_not_escape_teardown",
            "test_control_attach_pins_client_term_over_inherited_dumb",
            "test_control_bridge_burst_then_exit_delivers_full_tail",
            "test_control_bridge_coalesces_burst_when_send_lags",
            "test_control_bridge_forwards_recent_copy_buffer_as_text_frame",
            "test_control_bridge_ignores_copy_without_recent_input",
            "test_control_bridge_lists_tmux_answers_before_any_pane_output",
            "test_control_bridge_outer_cancellation_joins_child_tasks",
            "test_control_bridge_read_only_drops_input",
            "test_control_bridge_read_only_viewer_does_not_block_harness_send_keys",
            "test_control_bridge_seeds_streams_and_detaches",
            "test_control_bridge_streams_large_output_burst",
            "test_seed_alternate_screen_does_not_leak_primary_history",
            "test_seed_plain_shell_replays_no_modes",
            "test_seed_recovers_primary_screen_scrollback",
            "test_seed_rejoins_soft_wrapped_lines",
            "test_seed_replays_alt_screen_and_mouse_modes",
            "test_seed_restores_cursor_position",
            "test_tmux_clipboard_buffer_read_is_exact_and_bounded",
        )
    ),
    MarkerEntry(
        "tests/terminals/test_control_bridge.py::"
        "test_seed_full_height_pane_does_not_scroll_or_shift_cursor",
        "posix_only",
        "needs pyte, which the Windows install excludes",
    ),
    MarkerEntry(
        "tests/terminals/test_control_bridge.py::"
        "test_native_pbcopy_uses_consent_transport_not_host_clipboard",
        "posix_only",
        f"a /bin/sh pbcopy shim; {_UPSTREAM_TMUX_TERMINAL}",
    ),
    MarkerEntry(
        "tests/terminals/test_shell_inspection_tmux.py", "posix_only", _UPSTREAM_TMUX_TERMINAL
    ),
    *(
        MarkerEntry(
            f"tests/terminals/test_shell_inspection.py::{name}", "posix_only", _SHELL_INSPECTION
        )
        for name in (
            "test_reads_the_file_a_real_process_runs",
            "test_reads_a_real_process_table_for_the_pane",
        )
    ),
    *(
        MarkerEntry(f"tests/terminals/test_registry_io.py::{name}", "posix_only", _GIT_BASH_PWD)
        for name in (
            "test_working_directory_change_persists_across_sends",
            "test_launched_shell_starts_in_spec_cwd",
            "test_cwd_override_anchors_live_shell_in_subdirectory",
        )
    ),
    *(
        MarkerEntry(
            f"{_SWEEP_SERVER_ROUTES}test_terminal_files_route.py::{name}",
            "posix_only",
            _TERMINAL_FILES_REFUSED,
        )
        for name in (
            "test_stages_the_file_on_the_terminals_host_and_answers_its_path",
            "test_only_the_owner_may_send",
            "test_takes_a_file_of_exactly_ten_mib_and_refuses_one_byte_more",
            "test_a_body_that_isnt_its_declared_length_forwards_nothing",
            "test_a_stalled_body_times_out_and_frees_its_slot",
            "test_a_second_file_for_the_session_waits_its_turn",
            "test_a_data_dir_staging_would_refuse_is_refused_at_the_probe",
            "test_reaches_the_terminals_runner_by_control_routing",
            "test_says_a_quota_refusal_the_runner_answers_after_its_probe",
        )
    ),
    MarkerEntry(
        "tests/server/test_managed_hosts.py::test_resume_agent_sandbox_prepares_recorded_workspace",
        "posix_only",
        _REMOTE_PREP_SCRIPT,
    ),
    *(
        MarkerEntry(
            f"{_SWEEP_SERVER_ROUTES}test_sessions_upload_limits.py::"
            f"test_empty_policy_refuses_default_filesystem_types[bundle.zip-{content_type}]",
            "posix_only",
            "Windows mimetypes reads the registry, which names .zip application/x-zip-compressed",
        )
        for content_type in ("application/zip", "text/plain")
    ),
    MarkerEntry(
        "tests/server/integration/test_session_resources_rest.py::"
        "test_file_tools_round_trip_through_the_real_server",
        "posix_only",
        "writes its LF fixture with write_text, which stores CRLF on Windows",
    ),
    MarkerEntry(
        "tests/server/integration/test_sandbox_profile_launch.py::"
        "test_profile_acceptance_failure_rolls_back_session_and_preserves_reusable_upload[multipart]",
        "posix_only",
        "splits str(Path) artifact names on '/'; Windows joins them with backslashes",
    ),
    MarkerEntry(
        f"{_SWEEP_SERVER_ROUTES}test_extensions_routes.py::"
        "test_development_bundle_overrides_are_explicit_and_loud",
        "posix_only",
        "puts a raw Windows path into a JSON string; its backslashes are invalid escapes",
    ),
    MarkerEntry(
        "tests/server/test_admin_list.py::test_loader_unreadable_file_is_empty",
        "posix_only",
        "uses os.geteuid and chmod 000",
    ),
    MarkerEntry(
        "tests/server/test_subagent_routing.py::test_router_dir_for_session_is_owner_only",
        "posix_only",
        "asserts POSIX mode bits 0o700 on the router directory",
    ),
    MarkerEntry(
        "tests/server/test_turn_routing.py::test_a_declined_create_route_keeps_the_turn_hook"
        "[claude-native]",
        "posix_only",
        "searches the hook's command string; Windows registers it in exec form (command + args)",
    ),
    MarkerEntry(
        "tests/server/test_plane_processes.py::"
        "test_two_process_planes_share_data_without_sharing_routes_or_workers[explicit-planes]",
        "posix_only",
        "passes the server only PATH and LANG; a Windows Python needs SYSTEMROOT for Winsock",
    ),
)
# Windows sweep: runner environment filesystem confinement
MARKER_ENTRIES = (
    *MARKER_ENTRIES,
    MarkerEntry(
        "tests/runner/test_filesystem_path_isolation_e2e.py::"
        "test_absolute_path_refused_when_the_environment_is_confined",
        "posix_only",
        "sends the POSIX absolute path /etc/passwd; a Windows runner refuses a root-relative "
        "path as invalid_path before any reach check (tests/runner/test_fork_environment_"
        "filesystem_confinement.py covers the Windows forms)",
    ),
)
# Windows host autostart (W-413)
MARKER_ENTRIES = (
    *MARKER_ENTRIES,
    MarkerEntry(
        "tests/host/test_service.py::test_host_service_rejects_unsupported_platform",
        "posix_only",
        "the fork installs the host service on Windows through the Run key "
        "(tests/host/test_windows_service.py)",
    ),
)
# Windows terminal file staging: upstream's Windows refusal tests do not apply
MARKER_ENTRIES = (
    *MARKER_ENTRIES,
    *(
        MarkerEntry(
            target,
            "posix_only",
            "Windows stages terminal files through handle-relative opens "
            "(tests/terminals/test_file_staging_windows.py)",
        )
        for target in (
            "tests/terminals/test_file_staging.py::test_refuses_on_windows",
            "tests/runner/test_terminal_files.py::test_refuses_on_windows",
            "tests/runner/test_terminal_files.py::"
            "test_a_runner_without_posix_file_primitives_starts_and_says_files_are_unavailable",
        )
    ),
)
# Copilot gateway token helper: the fork refuses the Databricks Copilot gateway on Windows
MARKER_ENTRIES = (
    *MARKER_ENTRIES,
    MarkerEntry(
        "tests/inner/test_copilot_executor.py::"
        "test_gateway_token_command_failure_is_reported_without_output",
        "posix_only",
        "runs the POSIX sh -c auth command (tests/inner/test_copilot_gateway_windows.py)",
    ),
)
# Terminal launch with a refused clipboard worker: the clipboard bridge listens on a unix socket
MARKER_ENTRIES = (
    *MARKER_ENTRIES,
    MarkerEntry(
        "tests/inner/test_terminal.py::test_clipboard_worker_refusal_preserves_terminal_launch",
        "posix_only",
        "uses unix domain sockets",
    ),
)
# Cold-resume backup: the test's own eight threads os.replace onto one file at once
MARKER_ENTRIES = (
    *MARKER_ENTRIES,
    MarkerEntry(
        "tests/native/test_native_resume_backup.py::TestKeepOriginalHelper::"
        "test_concurrent_resumes_keep_one_original",
        "posix_only",
        "concurrent os.replace onto one target; Windows refuses a rename onto a file "
        "another rename is replacing (WinError 5)",
    ),
    MarkerEntry(
        "tests/test_workspace_fs.py::test_list_directory_reads_past_entries_without_metadata",
        "posix_only",
        "mocks Path.stat; Windows uses held-handle metadata "
        "(test_windows_list_skips_unreadable_entries)",
    ),
)

if sys.platform == "win32":
    MARKER_ENTRIES = (
        *MARKER_ENTRIES,
        MarkerEntry(
            "tests/server/integration/test_sessions_tunnel_three_layer.py::"
            "test_runner_disconnect_rechecks_tunnel_after_session_lookup[True]",
            "xfail",
            "Windows timing: the initial connect hook can take the test's lookup gate, letting "
            "the offline lookup finish before reconnect.",
        ),
    )

# These tests give the Copilot model provider a POSIX token command (`printf`, `cat`,
# `echo ...; exit 1`) that the Windows shell cannot run; the fork's Windows minting is
# covered by tests/inner/test_copilot_gateway_windows.py.
MARKER_ENTRIES = (
    *MARKER_ENTRIES,
    *(
        MarkerEntry(
            f"tests/inner/test_copilot_executor.py::{name}",
            "posix_only",
            "the provider token command is POSIX shell, which cmd.exe cannot run",
        )
        for name in (
            "test_compatible_provider_session_uses_byok_without_github_token",
            "test_compatible_provider_resumes_only_when_the_bearer_changes",
            "test_compatible_provider_token_failure_names_the_provider",
        )
    ),
)


@pytest.fixture(autouse=True)
def _copilot_readiness_follows_stubbed_cli(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Make the fork's Copilot checks follow the readiness tests' stubbed CLI lookup.

    Those tests declare which CLIs are installed through ``shutil.which``. The fork's SDK
    checks read the installed package and runtime cache instead, and its native check asks
    the program for its version, so the verdicts would depend on the machine.
    """
    if request.node.nodeid.split("::")[0] != "tests/onboarding/test_harness_readiness.py":
        return
    from omnigent.onboarding import copilot_auth, fork_copilot_install, harness_install

    def cli_installed() -> bool:
        return shutil.which("copilot") is not None

    monkeypatch.setattr(fork_copilot_install, "copilot_sdk_is_installed", cli_installed)
    monkeypatch.setattr(copilot_auth, "copilot_sdk_installed", cli_installed)
    probe = harness_install._harness_cli_version_string

    def version(spec: Any, binary: str, *args: Any, **options: Any) -> str | None:
        return "1.0.129" if spec.binary == "copilot" else probe(spec, binary, *args, **options)

    monkeypatch.setattr(harness_install, "_harness_cli_version_string", version)


MARKER_ENTRIES = (
    *MARKER_ENTRIES,
    MarkerEntry(
        "tests/onboarding/test_harness_install.py::"
        "test_versioned_specs_declare_bounds[anthropic-2.1.161-None]",
        "skip",
        "deliberate on every OS: the fork raises the oldest supported Claude Code to 2.1.333 "
        "(covered by tests/harnesses/claude_native/test_claude_skill_shell.py)",
    ),
)

MARKER_ENTRIES = (
    *MARKER_ENTRIES,
    MarkerEntry(
        "tests/server/routes/test_projects_crud.py::"
        "test_rollout_off_factory_project_update_can_repair_runtime",
        "skip",
        "a config update reads the project first, to keep its connections "
        "(covered by tests/server/routes/test_fork_project_connection_routes.py)",
    ),
)

MARKER_ENTRIES = (
    *MARKER_ENTRIES,
    *(
        MarkerEntry(
            "tests/server/integration/test_session_host_launch.py::"
            f"test_inline_launch_stamps_terminal_view_label_for_custom_native_harness[{harness}]",
            "skip",
            "a new native session also carries the fork's review label "
            "(covered by tests/server/test_fork_unattended.py)",
        )
        for harness in ("claude-native", "codex-native")
    ),
)

MARKER_ENTRIES = (
    *MARKER_ENTRIES,
    MarkerEntry(
        "tests/git_providers/test_azure_devops_descriptor.py::"
        "test_configured_hosts_are_not_claimed",
        "skip",
        "the fork supports Azure DevOps Server "
        "(covered by tests/git_providers/test_azure_devops_descriptor_fork.py)",
    ),
)

# These upstream tests count database reads or list the labels a fork drops. A session's
# project connection adds its own, which the project connection tests cover, so the rest of
# each test runs as if no session could have a connection.
_IDENTITY_SESSIONS = "tests/server/routes/test_factory_identity_sessions.py::"
_TESTS_WITHOUT_CONNECTIONS = frozenset(
    {
        "tests/server/routes/test_sessions_fork.py::test_fork_session_run_config_omitted_inherits",
        "tests/server/routes/test_sessions_fork.py::"
        "test_fork_same_agent_keeps_permission_mode_label",
        "tests/server/scheduled/test_fire.py::test_fired_session_is_filed_into_the_task_project",
        "tests/server/scheduled/test_fire.py::test_fresh_factory_run_permission_mode",
        "tests/server/integration/test_session_orchestration.py::"
        "test_factory_worker_permission_defaults_reuse_project_activity",
        f"{_IDENTITY_SESSIONS}test_no_sub_agent_that_skips_approval_runs_as_an_identity",
        f"{_IDENTITY_SESSIONS}test_factory_child_keeps_default_when_parent_mode_is_not_inherited",
        f"{_IDENTITY_SESSIONS}test_uploaded_child_uses_the_project_owners_factory_flag",
        f"{_IDENTITY_SESSIONS}test_launch_window_statement_budget",
        f"{_IDENTITY_SESSIONS}"
        "test_role_sessions_stay_in_their_project_on_single_family_and_bulk_moves",
        "tests/server/test_factory_turn_actor.py::test_sdk_notification_keeps_the_opening_sender",
        "tests/server/test_factory_lifecycle.py::test_default_project_delete_keeps_its_statements",
    }
)


@pytest.fixture(autouse=True)
def _upstream_reads_without_connections(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    if _base_nodeid(request) not in _TESTS_WITHOUT_CONNECTIONS:
        return
    from omnigent import project_connections
    from omnigent._fork import (
        project_connection_create,
        project_connection_enforce,
        project_connection_fork,
    )
    from omnigent.server.routes import projects
    from omnigent.server.routes.sessions import routes_core

    async def no_labels(*_args: object, **_kwargs: object) -> dict[str, str]:
        return {}

    async def no_connection(**_kwargs: object) -> project_connection_fork.ForkConnection:
        return project_connection_fork.ForkConnection()

    async def no_sweep(*_args: object, **_kwargs: object) -> object:
        return no_labels

    monkeypatch.setattr(projects, "plan_project_delete_sweep", no_sweep)
    monkeypatch.setattr(project_connections, "apply_project_connection_at_create", no_labels)
    monkeypatch.setattr(project_connection_create, "scheduled_connection", no_labels)
    monkeypatch.setattr(project_connection_fork, "fork_connection", no_connection)
    monkeypatch.setattr(project_connection_enforce, "configure_stores", lambda *_args: None)
    monkeypatch.setattr(project_connection_enforce, "_stores", None)
    monkeypatch.setattr(routes_core, "bind_upload_connection", lambda *_args: None)
    monkeypatch.setattr(routes_core, "family_to_move", no_labels)


# This upstream test compares the whole ``/v1/info`` feature map with upstream's own flags;
# tests/server/test_fork_info_admin_features.py covers what the fork adds.
_INFO_FEATURES_TEST = (
    "tests/server/integration/test_utility_endpoints.py::test_info_returns_expected_fields"
)


@pytest.fixture(autouse=True)
def _upstream_info_test_without_fork_features(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    if _base_nodeid(request) != _INFO_FEATURES_TEST:
        return
    from omnigent._fork.server_app import ForkServer

    monkeypatch.setattr(ForkServer, "add_frontend_features", lambda *_args: None)


# The upstream sign-in test reports a far-future code expiry and expects it back; the fork ends
# a sign-in at the server's own deadline (test_host_harness_login_expiry.py asserts that).
_LOGIN_EXPIRY_TEST = (
    "tests/server/integration/test_hosts_install_harness.py::"
    "test_codex_login_start_status_completion_and_logout"
)


@pytest.fixture(autouse=True)
def _host_expiry_wins_in_the_upstream_login_test(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Move the server's sign-in deadline past that test's expiry."""
    if _base_nodeid(request) != _LOGIN_EXPIRY_TEST:
        return
    from omnigent.server.routes import hosts

    monkeypatch.setattr(hosts, "HARNESS_LOGIN_TIMEOUT_S", 10**10)


# The upstream test that requires every workflow in ``.github/model-usage.json``.
_WORKFLOW_INVENTORY_TEST = (
    "tests/scripts/test_ci_usage.py::"
    "test_every_workflow_has_an_explicit_model_usage_classification"
)
# Fork workflows without a model consumer, which upstream's inventory does not list.
_FORK_WORKFLOWS = (
    "fork-docker-build.yml",
    "fork-release-ci.yml",
)


@pytest.fixture(autouse=True)
def _fork_workflows_in_the_model_usage_inventory(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Classify the fork's workflows as using no model, so the key scan reads them too."""
    if _base_nodeid(request) != _WORKFLOW_INVENTORY_TEST:
        return
    inventory = request.module.INVENTORY
    listed = inventory["non_model_workflows"]
    monkeypatch.setitem(inventory, "non_model_workflows", [*listed, *_FORK_WORKFLOWS])


@pytest.fixture(autouse=True)
def _fork_stores_have_a_write_owner(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Central settings own ``preferences`` rows like user settings do; the fork's routes that
    write project data are listed beside upstream's."""
    if _base_nodeid(request) != (
        "tests/server/test_plane_write_ownership.py::test_session_project_write_ownership"
    ):
        return
    policy = json.loads(request.module.POLICY_PATH.read_text(encoding="utf-8"))
    policy["session_scopes"]["preferences"].append("omnigent.stores.central_settings_store:")
    path = tmp_path / "plane_write_policy.json"
    path.write_text(json.dumps(policy), encoding="utf-8")
    monkeypatch.setattr(request.module, "POLICY_PATH", path)
    fork_writes = Path(__file__).with_name("fork_plane_write_allowlist.txt")
    allowed = tmp_path / "plane_write_allowlist.txt"
    allowed.write_text(
        request.module.ALLOWLIST_PATH.read_text(encoding="utf-8")
        + fork_writes.read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    monkeypatch.setattr(request.module, "ALLOWLIST_PATH", allowed)


# These tests look for a forward-slash fragment in the local store's own file paths, which
# have backslashes on Windows; the same scenarios run there on the volume store.
MARKER_ENTRIES = (
    *MARKER_ENTRIES,
    *(
        MarkerEntry(
            f"tests/spaces/{name}",
            "posix_only",
            "matches '/' in the local store's file paths; Windows paths have backslashes",
        )
        for name in (
            "test_space_changes.py::"
            "test_a_write_that_fails_before_its_revision_commits_leaves_no_change[local]",
            "test_space_changes.py::"
            "test_a_note_that_loses_every_slot_after_the_commit_does_not_fail_the_write"
            "[slots-taken-local]",
            "test_space_changes.py::"
            "test_a_note_that_loses_every_slot_after_the_commit_does_not_fail_the_write"
            "[io-error-local]",
            "test_space_user_folders.py::"
            "test_a_deleted_spaces_folder_goes_the_next_time_its_user_asks_for_it[local]",
        )
    ),
)


# A runner of a server with a Claude client label adds it to every claude-sdk worker it starts.
_AMBIENT_RUNNER_ENV = (*_AMBIENT_RUNNER_ENV, "OMNIGENT_SERVER_CLAUDE_CLIENT_LABEL")


_OFFLINE_PREWARM_TESTS = frozenset(
    {f"{_CONNECT}test_run_does_not_retry_failed_model_catalog_prewarm_while_offline"}
)


@pytest.fixture(autouse=True)
def _probe_modules_loaded_for_the_offline_prewarm_test(request: pytest.FixtureRequest) -> None:
    """Import the model probes first: the test expects the prewarm by the third fake reconnect.

    The host starts it once those modules are loaded, and hundreds of fake reconnects fit
    into a cold import.
    """
    if _base_nodeid(request) in _OFFLINE_PREWARM_TESTS:
        from omnigent.host import connect

        connect._import_model_probe_modules()


# These time a safety-check retry backoff of 1 to 50 ms. Windows' loop clock steps 15.6 ms and
# fires timers up to a step early, so the next denial joins the round that just waited it out.
_FINE_LOOP_CLOCK_TESTS = frozenset(
    f"{_SDK_EXECUTOR}{name}"
    for name in (
        "test_exhausted_safety_check_retries_stop_the_turn_with_an_explanation",
        "test_parallel_safety_check_denials_share_one_retry_round",
    )
)


@pytest.fixture(autouse=True)
def _fine_loop_clock_for_millisecond_backoff_tests(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Give those tests' event loops a clock as precise as on Linux."""
    if sys.platform != "win32" or _base_nodeid(request) not in _FINE_LOOP_CLOCK_TESTS:
        return
    init = asyncio.BaseEventLoop.__init__

    def init_with_fine_clock(loop, *args: object, **kwargs: object) -> None:
        init(loop, *args, **kwargs)
        loop._clock_resolution = time.get_clock_info("perf_counter").resolution

    # The loop is created after this fixture, when the test first runs on it.
    monkeypatch.setattr(asyncio.BaseEventLoop, "__init__", init_with_fine_clock)
    monkeypatch.setattr(asyncio.BaseEventLoop, "time", lambda loop: time.perf_counter())


# These expect the monotonic clock to show all of a 50 ms sleep. On Windows it moves in 15.6 ms
# steps before Python 3.13 and can show 47.
_SLEEP_BY_THE_CLOCK_TESTS = frozenset(
    {
        "tests/runner/test_app_sessions_native_events_options.py::"
        "test_events_model_change_takes_its_baseline_after_a_slow_boot",
    }
)


@pytest.fixture(autouse=True)
def _sleep_until_the_clock_shows_it(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    if sys.platform != "win32" or _base_nodeid(request) not in _SLEEP_BY_THE_CLOCK_TESTS:
        return
    sleep = time.sleep

    def sleep_by_the_clock(seconds: float) -> None:
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            sleep(0.001)

    monkeypatch.setattr(time, "sleep", sleep_by_the_clock)


# Tests that start the installed Codex or Claude Code, or the SDK's own copy, on purpose. The ones
# outside the end-to-end folders use a home of their own, without the person's login, or skip
# until the person or CI sets the variable that they name.
_REAL_HARNESS_TESTS = (
    *_E2E_LANES,
    "tests/codex_parity/",
    "tests/e2e_live/",
    "tests/harness_bench/",
    "tests/integration/",
    "tests/harnesses/codex_native/test_fork_codex_reviewer_model.py::"
    "test_codex_runs_a_request_only_after_a_clear_approval[",
    "tests/harnesses/codex_native/test_fork_codex_reviewer_model.py::"
    "test_the_reviewer_stays_after_a_model_change_and_is_in_no_picker",
    "tests/harnesses/codex_native/test_skill_discovery.py::test_installed_plugin_survives_marketplace_failure",
    "tests/harnesses/codex_native/test_skill_discovery.py::test_menu_matches_codex_repo_skill_precedence",
    "tests/inner/sandbox/test_harness_containment.py::"
    "test_installed_codex_native_commands_remain_inside_outer_sandbox",
    "tests/inner/test_claude_sdk_windows_static_helper_session.py::",
    "tests/inner/test_claude_worker_containment.py::",
    "tests/inner/test_codex_brokered_auth_e2e.py::test_real_codex_",
    "tests/inner/test_fork_claude_sdk_policy.py::"
    "test_policies_decide_calls_to_a_persons_own_mcp_server",
    "tests/native/test_fork_codex_server_switches.py::",
    "tests/runner/test_windows_runner_shutdown.py::test_owned_native_codex_",
    "tests/terminals/test_real_claude_windows_capture.py::",
    "tests/test_mcp_disabled_servers_codex_config.py::test_real_codex_",
)
_HARNESS_PROGRAM = re.compile(
    r"(?:^|[\\/])(?:codex|claude|copilot)(?:\.(?:exe|cmd|bat|ps1|js))?$", re.IGNORECASE
)
_COMMAND_WORD = re.compile(r"\"[^\"]*\"|'[^']*'|[^\s\"']+")
# RUNNER_TEMP: the CLIs that CI installs for its tests, without anybody's login.
_TEST_PROGRAM_ROOTS = tuple(
    Path(root).resolve()
    for root in {
        tempfile.gettempdir(),
        os.environ["OMNIGENT_DATA_DIR"],
        os.environ.get("RUNNER_TEMP") or tempfile.gettempdir(),
    }
)
_find_program = shutil.which  # Tests replace shutil.which.


class RealHarnessRefused(FileNotFoundError):
    """A test tried to start the installed harness; the code under test sees it as missing."""


def _is_script(word: str) -> bool:
    """Whether *word* is a script that ``omnigent.inner`` wrote to start a terminal's program."""
    return Path(word).name.startswith(("launch-", "omnigent-sandbox-")) and os.path.isfile(word)


def _installed_harness(command: object, path: str | None) -> str | None:
    """The installed harness that *command* starts, itself or through a terminal or launcher.

    A stand-in that a test wrote to its temporary folder is not one.
    """
    parts = [command] if isinstance(command, str | bytes | os.PathLike) else list(command)  # type: ignore[call-overload]
    texts = [os.fsdecode(part) for part in parts]
    # A terminal gets its program as one shell command line, a long or sandboxed one in a script.
    # Its arguments can be undecodable bytes, which os.fsdecode keeps on Linux but not on Windows.
    texts += [
        Path(text).read_text(encoding="utf-8", errors="surrogateescape")
        for text in " ".join(texts).split()
        if _is_script(text)
    ]
    lines = [_COMMAND_WORD.findall(text) for text in texts]
    # Elsewhere a bare "codex" can be any text, so there only a path counts.
    starts = lines if "new-session" in texts else lines[:1]
    named = {line[0] for line in starts if line}
    named |= {
        word for line in lines for before, word in itertools.pairwise(line) if before == "exec"
    }
    for word in (*texts, *(word.strip("\"'") for line in lines for word in line)):
        if not _HARNESS_PROGRAM.search(word) or not (word in named or os.path.dirname(word)):
            continue
        found = _find_program(word, path=path)
        if found is not None and _is_installed(found):
            return found
    return None


def _is_installed(found: str) -> bool:
    """Whether *found* is a harness outside the tests' own folders."""
    return any(
        _HARNESS_PROGRAM.search(program.name)
        and not any(program.is_relative_to(root) for root in _TEST_PROGRAM_ROOTS)
        for program in (Path(os.path.abspath(found)), Path(found).resolve())
    )


def _refuse_installed_harnesses() -> None:
    """Keep every test from starting a harness with the person's login.

    ``subprocess``, ``asyncio`` and the terminals all start their programs through ``Popen``.
    A program that a test's own server process starts is not seen.
    """
    start = subprocess.Popen.__init__

    @functools.wraps(start)
    def __init__(self: subprocess.Popen, *args: object, **kwargs: object) -> None:
        if not os.environ.get("PYTEST_CURRENT_TEST", "").startswith(_REAL_HARNESS_TESTS):
            env = kwargs.get("env")
            # Windows looks a bare name up on this process's own PATH, whatever env says.
            path = env.get("PATH") if isinstance(env, dict) and os.name != "nt" else None
            program = _installed_harness(args[0] if args else kwargs["args"], path)
            if program is not None:
                raise RealHarnessRefused(errno.ENOENT, "a test may not start it", program)
        start(self, *args, **kwargs)  # type: ignore[arg-type]

    subprocess.Popen.__init__ = __init__  # type: ignore[method-assign]


_refuse_installed_harnesses()


# These put a fake ``gh``, a shebang script, on PATH. Windows cannot start it by that name
# and runs the real ``gh`` instead.
_FAKE_GH_SCRIPT = "its fake gh is a shebang script; Windows would run the real gh"
MARKER_ENTRIES = (
    *MARKER_ENTRIES,
    MarkerEntry("tests/scripts/test_release_ci_gate.py", "posix_only", _FAKE_GH_SCRIPT),
    *(
        MarkerEntry(f"tests/scripts/{name}", "posix_only", _FAKE_GH_SCRIPT)
        for name in (
            "test_dependabot_automerge.py::test_action_and_hook_advisories_block_unattended_merge",
            "test_dependabot_automerge.py::test_android_action_update_requires_unsigned_build",
            "test_dependabot_automerge.py::test_auto_approval_invalidates_legacy_readiness_before_succeeding",
            "test_dependabot_automerge.py::test_bad_candidate_does_not_stop_later_merges",
            "test_dependabot_automerge.py::test_candidate_changed_during_scanning_is_not_merged",
            "test_dependabot_automerge.py::test_changed_package_with_medium_advisory_can_merge",
            "test_dependabot_automerge.py::test_dependency_automerge_requires_windows_hard_checks",
            "test_dependabot_automerge.py::test_dependency_readiness_does_not_wait_on_either_gate",
            "test_dependabot_automerge.py::test_exact_manifest_pins_use_production_worker",
            "test_dependabot_automerge.py::test_expanded_advisories_block_changed_versions",
            "test_dependabot_automerge.py::test_expanded_updates_require_their_actual_jobs",
            "test_dependabot_automerge.py::test_expanded_updates_use_production_entry_points",
            "test_dependabot_automerge.py::test_full_dependency_coverage_marker_blocks_older_runs",
            "test_dependabot_automerge.py::test_human_approval_does_not_depend_on_pypi",
            "test_dependabot_automerge.py::test_ineligible_changes_keep_human_review",
            "test_dependabot_automerge.py::test_live_main_ref_controls_ci_freshness_despite_stale_pr_base",
            "test_dependabot_automerge.py::test_local_action_updates_require_executed_consumer_jobs",
            "test_dependabot_automerge.py::test_manual_dependency_review_uses_existing_approval_rules",
            "test_dependabot_automerge.py::test_merge_mode_never_falls_back_to_workflow_token",
            "test_dependabot_automerge.py::test_merge_ready_is_a_commit_status_not_a_job_check",
            "test_dependabot_automerge.py::test_merge_uses_exact_head_after_completed_reports",
            "test_dependabot_automerge.py::test_missing_parser_preserves_manual_readiness_and_denies_automatic_exemption",
            "test_dependabot_automerge.py::test_no_merge_without_reports_and_required_checks",
            "test_dependabot_automerge.py::test_npm_prunes_only_unreachable_entries",
            "test_dependabot_automerge.py::test_ordinary_and_report_mode_readiness_do_not_post_incidental_failures",
            "test_dependabot_automerge.py::test_ordinary_pr_readiness_never_loads_dependency_policy_or_reviews",
            "test_dependabot_automerge.py::test_pre_selection_heads_cannot_use_old_smoke_ci",
            "test_dependabot_automerge.py::test_real_approval_entry_point_preserves_review_unless_pilot_enabled",
            "test_dependabot_automerge.py::test_report_mode_checks_advisories_without_automatic_approval",
            "test_dependabot_automerge.py::test_report_mode_is_read_only_and_existing_advisories_do_not_disqualify",
            "test_dependabot_automerge.py::test_required_workflow_must_test_current_head_and_base",
            "test_dependabot_automerge.py::test_scan_pin_exception_is_separate_from_merge_authorization",
            "test_dependabot_automerge.py::test_scoped_dependency_ci_requires_executed_consumer_jobs",
            "test_dependabot_automerge.py::test_shared_checkout_refresh_cannot_enable_release_oidc",
            "test_dependabot_automerge.py::test_skipped_label_run_does_not_hide_real_e2e_result",
            "test_dependabot_automerge.py::test_successful_dependency_evidence_preserves_existing_ci_posting_policy",
            "test_dependabot_automerge.py::test_tested_action_transition_covers_other_occurrences",
            "test_dependabot_automerge.py::test_worker_bounds_readiness_dispatch_for_each_head",
            "test_dependabot_automerge.py::test_worker_only_recovers_ci_blocked_by_a_now_green_scan",
            "test_dependabot_automerge.py::test_worker_refreshes_only_green_stale_candidates",
            "test_dependabot_automerge.py::test_worker_refreshes_stale_approval_without_merging",
            "test_dependabot_cargo_updates.py::test_cargo_existing_edge_consumption_uses_cli_security_gate",
            "test_dependabot_cargo_updates.py::test_cargo_graph_updates_use_trusted_cli",
            "test_dependabot_npm_updates.py::test_added_transitive_versions_must_pass_merge_advisory_inventory",
            "test_dependabot_npm_updates.py::test_malformed_workspace_value_does_not_abort_later_prs",
            "test_dependabot_npm_updates.py::test_reused_child_edges_must_pass_merge_advisory_inventory",
            "test_dependabot_npm_updates.py::test_shared_update_through_worker_checks_executed_consumer_step",
            "test_dependabot_python_updates.py::test_beta_update_through_worker_still_requires_advisories",
            "test_dependabot_python_updates.py::test_changed_edge_to_existing_pin_uses_worker_advisory_inventory",
            "test_dependabot_python_updates.py::test_manifest_and_new_transitive_use_real_worker_checks",
            "test_merge_ready_workflow.py::test_command_records_durable_intent_without_attempting_a_merge",
            "test_merge_ready_workflow.py::test_direct_fallback_rechecks_readiness_and_intent",
            "test_merge_ready_workflow.py::test_direct_fallback_requires_fresh_green_and_the_evaluated_head",
            "test_merge_ready_workflow.py::test_evaluation_keeps_the_head_that_acquired_the_lock",
            "test_merge_ready_workflow.py::test_expired_green_cannot_merge_via_auto",
            "test_merge_ready_workflow.py::test_explicit_reevaluation_can_revoke_unlabelled_green",
            "test_merge_ready_workflow.py::test_incidental_mentions_do_not_record_merge_intent",
            "test_merge_ready_workflow.py::test_obsolete_request_does_not_merge",
            "test_merge_ready_workflow.py::test_only_authorized_commands_can_record_intent",
            "test_merge_ready_workflow.py::test_resolver_does_not_publish_head_after_api_failure",
            "test_merge_ready_workflow.py::test_resolver_rejects_invalid_pr_without_api_call",
            "test_merge_ready_workflow.py::test_resolver_rejects_invalid_sha",
            "test_merge_ready_workflow.py::test_resolver_returns_full_current_head",
            "test_merge_ready_workflow.py::test_resolver_skips_closed_or_superseded_head",
            "test_merge_ready_workflow.py::test_surviving_evaluation_enables_the_current_request",
            "test_security_gate.py::test_access_fails_closed_on_changed_or_incomplete_api_data",
            "test_security_gate.py::test_action_ci_access_preserves_manual_exceptions",
            "test_security_gate.py::test_actions_pass_real_policy_before_ci",
            "test_security_gate.py::test_dependabot_waiver_lookup_fails_closed",
            "test_security_gate.py::test_explicit_scan_waiver_preserves_manual_handling",
            "test_security_gate.py::test_finds_completed_scan_beyond_first_unfiltered_page",
            "test_security_gate.py::test_held_scan_preserves_existing_approval_handling",
            "test_security_gate.py::test_invalid_pr_environment_has_access_denied_annotation",
            "test_security_gate.py::test_manual_ci_waiver_still_verifies_bot_and_head",
            "test_security_gate.py::test_manual_scan_waiver_controls_pin_only_ci_gate",
            "test_security_gate.py::test_missing_scan_preserves_existing_timeout_policy",
            "test_security_gate.py::test_package_ci_does_not_wait_for_scan_or_advisories",
            "test_security_gate.py::test_waits_for_newer_scan_instead_of_accepting_old_success",
        )
    ),
)


# ``openapi.json`` stays upstream's file. These are the places where the fork's routes and
# fields make the generated spec differ from it.
_FORK_OPENAPI_PLACES = (
    ("components", "schemas", "AcpAgentRequest"),
    ("components", "schemas", "CentralSettingUpdate"),
    ("components", "schemas", "HarnessStartup"),
    ("components", "schemas", "McpServerSummary", "properties", "agent"),
    ("components", "schemas", "PluginSummary", "properties", "harness"),
    ("components", "schemas", "ProjectSessionCreateRequest", "properties", "execution_mode"),
    ("components", "schemas", "SessionCreateRequest", "properties", "execution_mode"),
    ("components", "schemas", "SessionForkRequest", "properties", "permission_mode"),
    ("components", "schemas", "UpdateHarnessRequest"),
    ("paths", "/v1/central-settings"),
    ("paths", "/v1/central-settings/{name}"),
    ("paths", "/v1/central-settings/{name}/hosts"),
    ("paths", "/v1/hosts/{host_id}/acp-agents"),
    ("paths", "/v1/hosts/{host_id}/acp-agents/{agent_id}"),
    ("paths", "/v1/hosts/{host_id}/acp-model-options/{slug}"),
    ("paths", "/v1/hosts/{host_id}/credentials/{provider}", "get", "parameters"),
    ("paths", "/v1/hosts/{host_id}/harnesses/report"),
    ("paths", "/v1/hosts/{host_id}/harnesses/{harness}/model-options", "get", "description"),
    ("paths", "/v1/hosts/{host_id}/harnesses/{harness}/model-options", "get", "parameters"),
    ("paths", "/v1/hosts/{host_id}/harnesses/{harness}/update"),
    ("paths", "/v1/hosts/{host_id}/mcp-servers", "get", "parameters"),
    ("paths", "/v1/hosts/{host_id}/plugins", "get", "parameters"),
    ("paths", "/v1/projects/{project_id}", "delete", "description"),
    ("paths", "/v1/projects/{project_id}/connections/{family}"),
)


def without_fork_openapi_places(generated: dict, upstream: dict) -> dict:
    """Return *generated* with upstream's value, or none, in each place the fork changes."""
    for *parents, key in _FORK_OPENAPI_PLACES:
        ours, theirs = generated, upstream
        for parent in parents:
            ours, theirs = ours[parent], theirs[parent]
        if key in theirs:
            ours[key] = theirs[key]
        else:
            ours.pop(key, None)
    return generated


@pytest.fixture(autouse=True)
def _openapi_drift_test_ignores_fork_places(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Compare ``openapi.json`` with the spec minus what the fork adds to it."""
    if _base_nodeid(request) != (
        "tests/server/test_openapi_drift.py::test_openapi_json_matches_generator_output"
    ):
        return
    dump = request.module._load_dump_openapi_module()
    upstream = json.loads(request.module._OPENAPI_JSON_PATH.read_text(encoding="utf-8"))
    generate = dump.generate_spec
    monkeypatch.setattr(
        dump, "generate_spec", lambda: without_fork_openapi_places(generate(), upstream)
    )
    monkeypatch.setattr(request.module, "_load_dump_openapi_module", lambda: dump)


@pytest.fixture(autouse=True)
def _fake_acp_agent_is_ascii(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Upstream writes the fake agent in the ANSI code page; Python reads the file as UTF-8."""
    if sys.platform == "win32" and _base_nodeid(request).startswith(_ACP_EXECUTOR):
        agent = request.module._FAKE_ACP_AGENT.replace("\N{EM DASH}", "-")
        monkeypatch.setattr(request.module, "_FAKE_ACP_AGENT", agent)


# The refusal of a gated native harness names the Windows gate, not a vendor installer
# (tests/onboarding/test_native_psmux_readiness.py covers both platforms).
_GATED_HINT = (
    "asserts the install or sign-in hint of a native harness that Windows refuses by design; "
    "the fork's hint says so instead"
)
MARKER_ENTRIES = (
    *MARKER_ENTRIES,
    *(
        MarkerEntry(f"tests/{name}", "posix_only", _GATED_HINT)
        for name in (
            "onboarding/test_harness_install.py::"
            "test_setup_hint_for_native_cursor_points_at_vendor_installer",
            "onboarding/test_harness_install.py::"
            "test_setup_hint_for_native_kiro_points_at_vendor_installer",
            *(
                "onboarding/test_harness_install.py::"
                f"test_harness_setup_hint_antigravity_surfaces_sign_in[{spelling}]"
                for spelling in (
                    "antigravity-native",
                    "native-antigravity",
                    "agy-native",
                    "native-agy",
                )
            ),
            "host/test_connect.py::"
            "test_handle_launch_native_cursor_message_points_at_cursor_installer",
            "harnesses/antigravity_native/test_antigravity_native_credentials.py::"
            "test_host_setup_hint_preserves_saved_credential_error",
            "harnesses/antigravity_native/test_antigravity_native_credentials.py::"
            "test_host_setup_hint_falls_back_for_unexpected_credential_error",
        )
    ),
)


_HOST_TOOLS = "tests/tools/builtins/test_host_tool_isolation.py::"
MARKER_ENTRIES = (
    *MARKER_ENTRIES,
    MarkerEntry(
        f"{_HOST_TOOLS}test_isolation_applies_to_sandboxed_agents_only[os_env2-True]",
        "posix_only",
        "expects a default sandbox that confines writes; the Windows default does not",
    ),
    *(
        MarkerEntry(f"{_HOST_TOOLS}{name}", "posix_only", _WINDOWS_EXPANDUSER)
        for name in (
            "test_declared_cwd_of_an_unisolated_server_is_resolved_not_enforced",
            "test_declared_cwd_of_an_isolated_server_expands_home_and_falls_back_privately",
        )
    ),
    *(
        MarkerEntry(
            f"{_HOST_TOOLS}{name}",
            "posix_only",
            "checks POSIX mode bits; on Windows the user's profile ACL protects the folder",
        )
        for name in (
            "test_declared_uv_project_gets_a_runner_owned_environment",
            "test_uv_environments_root_falls_back_when_shared",
        )
    ),
)


@pytest.fixture(autouse=True)
def _windows_attachment_write_follows_the_test_fake(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Upstream fails the POSIX cache write; Windows writes through its own placement."""
    if os.name != "nt" or _base_nodeid(request) != (
        "tests/inner/test_codex_native_executor.py::"
        "test_failed_text_attachment_spill_preserves_original_for_native_refusal"
    ):
        return
    from omnigent.inner import native_attachments, windows_attachments

    monkeypatch.setattr(
        windows_attachments,
        "_place",
        lambda *args, **kwargs: native_attachments._place_no_follow(*args, **kwargs),
    )


# Claude Code sets this for its own child processes, and it turns our telemetry off too.
_AMBIENT_RUNNER_ENV = (*_AMBIENT_RUNNER_ENV, "DISABLE_TELEMETRY")

# This module names os.geteuid() in parametrize lists at import.
_GETEUID_AT_IMPORT_MODULES = (
    *_GETEUID_AT_IMPORT_MODULES,
    "tests/onboarding/test_ollama_listener_owner.py",
)

# Both plant a Git repository with a missing object and an upload-pack script.
_PLANTED_REPO_FILES = frozenset(
    {
        "tests/runtime/test_uncontained_git_read.py",
        "tests/runner/test_github_resource_local_git_reads.py",
    }
)


@pytest.fixture(autouse=True)
def _planted_repositories_work_on_windows(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Let the files above delete Git's read-only objects and plant a script Git can start.

    Without the script, a test that no read starts it would pass for the wrong reason.
    """
    if sys.platform != "win32":
        return
    if request.node.nodeid.replace("\\", "/").split("::", 1)[0] not in _PLANTED_REPO_FILES:
        return
    unlink, git = Path.unlink, request.module._git

    def unlink_read_only(self: Path, missing_ok: bool = False) -> None:
        if self.exists():
            self.chmod(0o600)
        unlink(self, missing_ok=missing_ok)

    def git_with_a_shell_path(cwd: Path, *args: str) -> object:
        if args[:2] == ("config", "remote.origin.uploadpack"):
            # Git starts it through sh, which drops backslashes and needs LF lines.
            script = Path(args[2])
            script.write_bytes(script.read_bytes().replace(b"\r\n", b"\n"))
            args = (*args[:2], script.as_posix())
        return git(cwd, *args)

    monkeypatch.setattr(Path, "unlink", unlink_read_only)
    monkeypatch.setattr(request.module, "_git", git_with_a_shell_path)


@pytest.fixture(autouse=True)
def _gitlink_cache_test_has_time_for_its_git_processes(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """That test starts 213 Git processes in a 30 s budget; Windows needs about 120 ms for each."""
    if sys.platform == "win32" and _base_nodeid(request) == (
        "tests/runtime/test_uncontained_git_read.py::"
        "test_gitlink_cache_keeps_the_root_across_more_than_sixty_four_indexes"
    ):
        clock = types.SimpleNamespace(monotonic=lambda: time.monotonic() + 120)
        monkeypatch.setattr(request.module, "time", clock)


_REIMPORTED_BY_A_TEST = (
    "omnigent.llms",
    "omnigent.util.reasoning_effort",
    "omnigent.server.routes.sessions",
)


@pytest.fixture(autouse=True)
def _reimported_modules_are_put_back(request: pytest.FixtureRequest) -> Iterator[None]:
    """That file imports these packages a second time and keeps the copies.

    Later tests in the process would patch a copy that the code under test does not use.
    """
    if not _base_nodeid(request).startswith("tests/llms/test_init_lazy_imports.py::"):
        yield
        return

    def loaded() -> dict[str, types.ModuleType]:
        return {
            name: module
            for name, module in sys.modules.items()
            if any(name == top or name.startswith(f"{top}.") for top in _REIMPORTED_BY_A_TEST)
        }

    before = loaded()
    yield
    for name in loaded():
        del sys.modules[name]
    sys.modules.update(before)
    for name, module in before.items():
        parent, _, attribute = name.rpartition(".")
        setattr(sys.modules[parent], attribute, module)


@pytest.fixture(autouse=True)
def _pr_panel_is_loaded_before_its_reset(_forget_cached_gh_accounts: None) -> Iterator[None]:
    """A new host process imports the PR panel on a thread, and a short test ends before that.

    ``_forget_cached_gh_accounts`` then resets a half-loaded module. The import here waits
    for the thread's own.
    """
    yield
    if any(thread.name == "pull-request-metadata-check" for thread in threading.enumerate()):
        importlib.import_module("omnigent.runner.github_resource")


_NATIVE_LAUNCH_PROJECT = "tests/cli/test_native_launch_project.py"
_MTLS = "tests/inner/egress/test_mtls_and_http2.py::"
_MTLS_POSIX_PATH = "declares certificates by POSIX absolute paths, which Windows calls relative"
_TCP_EGRESS = "tests/inner/sandbox/test_tcp_egress.py::"
_KIMI_GATE = "tests/inner/test_kimi_policy_gate.py::"
_OLLAMA_OWNER = f"{_ONB}test_ollama_listener_owner.py::"
_GENIE_APP = f"{_ONB}test_genie_app_server.py::"
_GENIE_SETUP = f"{_ONB}test_genie_setup.py::"
_UNCONTAINED_GIT = "tests/runtime/test_uncontained_git_read.py::"
_WATCH = "tests/runner/test_tool_dispatch_watch.py::"
_PR_METADATA_GH = "tests/runner/test_pull_request_metadata_gh.py::"
_AGY = "tests/harnesses/antigravity_native/"
_OFF_PATH_CLI = (
    "its CLI has no suffix; Windows only finds a program with a PATHEXT suffix in the "
    "fallback folders"
)
_WATCH_CMD = (
    "quotes its check commands for a POSIX shell; Windows runs them in cmd.exe "
    "(tests/runner/test_tool_dispatch_watch_windows.py)"
)


def _posix_only(prefix: str, reason: str, *names: str) -> tuple[MarkerEntry, ...]:
    return tuple(MarkerEntry(f"{prefix}{name}", "posix_only", reason) for name in names)


MARKER_ENTRIES = (
    *MARKER_ENTRIES,
    MarkerEntry(
        "tests/runtime/test_caps.py::test_runner_caps_path_imports_no_db",
        "skip",
        "the fork's settings load omnigent.server.feature_flags with the package "
        "(tests/test_fork_patch_guards.py checks that nothing heavy comes with it)",
    ),
    MarkerEntry(_NATIVE_LAUNCH_PROJECT, "posix_only", _NATIVE_CONSOLE_REFUSED),
    *_posix_only(
        _CONFIGURE_MODELS,
        _ONB_SHEBANG_FAKE,
        "test_a_sign_in_that_does_not_complete_keeps_genie_signed_out",
        "test_genie_drill_in_installs_then_adds_a_workspace_through_genie",
        "test_a_signed_in_genie_switches_workspace_and_reuses_a_profile_by_url",
        "test_genie_signs_in_again_when_the_profile_expired",
        "test_genie_says_why_it_cannot_use_a_workspace",
        "test_a_genie_that_does_not_start_offers_a_retry",
        "test_a_genie_missing_a_later_request_falls_back_to_its_own_screen",
        "test_an_older_genie_signs_in_on_its_own_screen",
    ),
    *_posix_only(
        _GENIE_APP,
        _ONB_SHEBANG_FAKE,
        "test_lists_profiles",
        "test_reads_the_startup_check",
        "test_selects_an_access_profile",
        "test_an_older_genie_is_unsupported",
        "test_keeps_genies_error_text",
        "test_signs_in_and_waits_for_the_end",
        "test_browser_none_is_a_sign_in_that_needs_the_command",
        "test_a_sign_in_that_runs_too_long_is_cancelled",
        "test_a_cancelled_sign_in_is_cancelled_not_failed",
        "test_a_genie_that_does_not_answer_in_time_is_a_refusal_with_a_reason",
        "test_a_genie_that_does_not_start_says_why",
    ),
    *_posix_only(
        _GENIE_SETUP,
        _ONB_SHEBANG_FAKE,
        "test_the_installed_genie_is_checked_with_its_version",
        "test_ctrl_c_during_the_version_check_stops_genie",
        "test_cancelling_the_wait_cancels_genies_sign_in",
        "test_a_failed_startup_check_still_keeps_the_chosen_profile",
    ),
    *_posix_only(
        _ONB,
        _OFF_PATH_CLI,
        "test_harness_install.py::test_cli_installed_finds_binary_off_path",
        "test_harness_install.py::test_try_install_harness_cli_success_when_binary_off_path",
    ),
    *_posix_only(
        "tests/",
        _OFF_PATH_CLI,
        "test_goose_native.py::test_resolve_goose_executable_uses_fallback_ladder",
    ),
    *_posix_only(
        _OLLAMA_OWNER,
        "compares POSIX user ids",
        "test_lsof_listing_without_root_is_unknown_not_trusted",
        "test_complete_listing_of_trusted_owners_is_trusted",
        "test_foreign_uid_in_partial_lsof_listing_is_still_foreign",
        "test_non_linux_listing_completeness_requires_root",
        "test_uid_in_another_accounts_subuid_range_is_foreign_under_strict_and_trusted_under_foreign",
        "test_passwdless_uid_outside_other_accounts_ranges_is_unknown_and_offered",
        "test_subuid_ranges_skip_the_current_user_and_malformed_lines",
    ),
    *_posix_only(
        "tests/runtime/test_provider_spawn_env.py::",
        "expects a local Ollama to be detected; upstream does not on Windows, where it "
        "reads no listener owner",
        "test_live_ollama_cannot_shadow_codex_fallback",
    ),
    *_posix_only(
        f"{_AGY}test_antigravity_argv_token_hidepid.py::",
        "reads os.getuid() to tell accounts apart in /proc, neither of which Windows has",
        "test_with_the_refusal_on_an_unknown_proc_with_readable_other_cmdlines_refuses",
        "test_with_the_refusal_on_an_unknown_proc_with_unreadable_other_cmdlines_launches",
        "test_with_the_refusal_off_an_unknown_proc_with_readable_other_cmdlines_warns",
        "test_with_the_refusal_off_an_unknown_proc_launches_silently",
    ),
    *_posix_only(
        f"{_AGY}test_antigravity_refusal_keeps_state.py::",
        _HM_REFUSED,
        "test_a_refused_cli_launch_fails_before_any_session_is_created",
        "test_a_resume_is_not_refused_before_the_server_starts",
        "test_a_resume_picker_is_not_refused_before_it_opens",
    ),
    *_posix_only(
        _MTLS,
        _MTLS_POSIX_PATH,
        "test_parser_accepts_mtls_on_both_backends",
        "test_parser_mtls_allows_same_host_different_ports_and_rejects_duplicate",
        "test_uploaded_bundle_rejects_literal_mtls_paths_and_resolves_host_identity",
    ),
    *_posix_only(
        _MTLS,
        "renames a link over a directory link, which Windows refuses",
        "test_mtls_source_and_ca_protection_rejects_overlapping_grants",
    ),
    *_posix_only(
        _MTLS,
        "the upstream server answers and closes during an upload; Windows aborts such a "
        "connection and drops the answer (WinError 10053)",
        "test_proxy_h2_client_falls_back_to_http1_only_upstream_and_pins_fallback_ca",
    ),
    *_posix_only(
        _TCP_EGRESS,
        "starts the TCP egress broker, which needs a Unix sandbox and Unix sockets",
        "test_attach_tcp_egress_adds_hosts_overlay_on_linux_bwrap",
        "test_attach_tcp_egress_fallback_and_rematerialize_cleanup",
        "test_attach_tcp_egress_skips_hosts_overlay_on_macos_seatbelt",
        "test_loopback_relay_round_trips_each_route_and_server_first_half_close",
        "test_loopback_relay_preserves_end_to_end_tls_hostname_verification",
        "test_loopback_relay_denies_bad_token_unknown_route_and_missing_socket",
        "test_broker_stop_and_relay_stop_cut_live_loopback_connections",
    ),
    *_posix_only(
        _COPY_ON_WRITE,
        "runs the copy-on-write keeper, which needs Linux extended attributes",
        "test_isolated_keeper_ignores_pythonpath",
    ),
    *_posix_only(
        _KIMI_GATE,
        "its fake kimi is a #!/bin/sh script, which Windows cannot start",
        "GovernedKimiAcpTest",
    ),
    *_posix_only(
        _KIMI_GATE,
        "links a suffixless ripgrep into a private folder and pins copies with O_NOFOLLOW and "
        "mkfifo checks, which Windows lacks",
        "KimiRipgrepLinkTest",
    ),
    *_posix_only(
        _KIMI_GATE,
        "looks for POSIX paths in a macOS seatbelt profile",
        "SeatbeltReadOnlyPathsTest::test_read_only_paths_are_denied_after_the_write_grants",
    ),
    *_posix_only(
        _UNCONTAINED_GIT,
        "puts a newline in a folder name, which Windows refuses",
        "test_dirty_submodule_with_newline_in_path_is_listed",
    ),
    *_posix_only(
        "tests/runner/test_github_resource_local_git_reads.py::",
        "expects /dev/null as the hooks folder; Windows uses nul "
        "(tests/test_windows_path_fixes.py)",
        "test_pr_panel_reads_override_planted_hooks_and_fsmonitor",
    ),
    *_posix_only(
        "tests/",
        _MODE_BITS,
        "test_opencode_native_policy_headers_file.py::PolicyHeadersFileTest::"
        "test_headers_are_written_owner_only",
        "test_qwen_native_context_window_launch.py::"
        "test_qwen_system_settings_start_from_the_platform_default_and_keep_named_defaults",
    ),
    *_posix_only(
        "tests/",
        _HM_NO_SIGKILL,
        "test_opencode_native_listener_ownership.py::test_lookup_walks_to_a_grandchild_listener",
    ),
    *_posix_only(
        "tests/",
        "sends itself SIGTERM; Windows ends the process at once and runs no handler",
        "test_dedicated_server_record.py::"
        "test_sigterm_clears_the_record_and_still_ends_the_process",
    ),
    *_posix_only(
        _WATCH,
        "expects a lone surrogate to stop a launch; Windows commands are UTF-16",
        "test_validate_watch_set_args_contract_and_malformed_launch_strings",
    ),
    *_posix_only(
        _WATCH,
        _WATCH_CMD,
        "test_watch_ttl_interrupts_blocked_subprocess_and_stops_silently",
        "test_watch_consecutive_errors_reset_and_untrusted_stderr_in_inbox",
    ),
    *_posix_only(
        "tests/server/routes/test_runner_connect_wait_contract.py::",
        "Windows' monotonic clock moves in 15.6 ms steps before Python 3.13: the 50 ms budget "
        "still reads 46 ms when the second lookup starts",
        "test_expired_connect_wait_does_not_start_another_lookup",
    ),
    *_posix_only(
        "tests/server/routes/test_factory_ticket_activity_forward.py::",
        "serves on Unix sockets, which asyncio does not have on Windows",
        "test_cancelling_the_project_plane_closes_its_peer_off_the_loop",
    ),
    *_posix_only(
        "tests/server/test_accounts.py::",
        "waits for a file path that ends in /<space>/space.json; Windows paths have backslashes",
        "test_an_account_ended_while_its_socket_is_admitted_gets_no_snapshot",
    ),
    *_posix_only(
        "tests/github/test_ui_worker_isolation.py::",
        "its nested pytest gets the fake home in HOME, but reads the real one from USERPROFILE",
        "test_parallel_workers_get_separate_config_homes",
        "test_serial_run_isolates_only_its_own_stack[default]",
        "test_serial_run_isolates_only_its_own_stack[empty]",
    ),
    *_posix_only(
        _PR_METADATA_GH,
        _FAKE_GH_SCRIPT,
        "test_a_marked_read_runs_gh_with_the_active_token_and_names_its_login",
        "test_a_login_gh_wont_name_reads_as_today",
    ),
)


# A Windows server refuses spaces (tests/stores/test_fork_space_store_windows.py), so the store
# is upstream's own there and these scenarios keep its POSIX file rules.
MARKER_ENTRIES = (
    *MARKER_ENTRIES,
    *(
        MarkerEntry(target, "posix_only", f"spaces are refused on Windows; {reason}")
        for target, reason in (
            (
                "tests/stores/test_space_store.py::"
                "test_batch_reads_answer_each_path_as_reading_it_alone_does[local]",
                "opening a directory raises PermissionError there, not IsADirectoryError",
            ),
            (
                "tests/stores/test_space_store.py::"
                "test_deletion_racing_renames_and_writes_leaves_nothing_behind[local]",
                "a directory with an open file cannot be moved there",
            ),
            (
                "tests/spaces/test_space_service.py::"
                "test_concurrent_writes_to_a_ruled_collection_all_land",
                "a path resolved while another thread creates it can keep its verbatim prefix",
            ),
        )
    ),
)


MARKER_ENTRIES = (
    *MARKER_ENTRIES,
    MarkerEntry(
        f"{_CN_MAIN}test_claude_terminal_request_injects_claude_config",
        "posix_only",
        "compares the whole launch env, which also carries PATH on Windows",
    ),
)

MARKER_ENTRIES = (
    *MARKER_ENTRIES,
    MarkerEntry(
        "tests/harnesses/claude_native/test_config_edit_guard.py::"
        "test_relocated_user_config_dir_asks_first",
        "posix_only",
        "expects a rule with a drive letter, which Claude Code does not match; ours is //d/... "
        "(test_bridge_patches_windows.py)",
    ),
    *_posix_only(
        "tests/server/routes/test_spaces_owner_cache.py::",
        "spaces are refused on Windows; hooks file opens and reads by POSIX paths",
        "test_a_socket_admission_reads_the_viewers_registration_once",
        "test_an_overflowing_collection_is_reconciled_with_a_snapshot[within-its-page-bound]",
        "test_a_viewer_revoked_during_an_overflow_re_read_receives_no_snapshot[through-the-route]",
        "test_a_commit_made_while_the_flag_flickers_off_reaches_a_live_socket_by_a_reconnect"
        "[with-the-feature-on]",
        "test_a_commit_made_while_the_flag_flickers_off_reaches_a_live_socket_by_a_reconnect"
        "[with-the-feature-on-left-off]",
        "test_turning_the_feature_off_stops_a_snapshot_between_its_collections",
    ),
    *_posix_only(
        "tests/",
        "spaces are refused on Windows",
        "server/test_accounts.py::"
        "test_ending_a_user_s_account_or_sessions_closes_their_space_sockets",
        "spaces/test_space_commit_hook.py::"
        "test_a_committed_create_is_announced_even_when_its_index_write_fails[local-production]",
    ),
    MarkerEntry(
        "tests/harnesses/copilot_native/test_bridge.py::test_inject_interrupt_and_kill_session",
        "skip",
        "expects the Escape that the Copilot CLI ignores; Stop sends one Ctrl+C "
        "(tests/harnesses/copilot_native/test_copilot_native_pane.py)",
    ),
    MarkerEntry(
        "tests/harnesses/copilot_native/test_bridge.py::test_write_and_read_tmux_target",
        "posix_only",
        _POSIX_PATH_LITERALS,
    ),
    MarkerEntry(
        "tests/harnesses/copilot_native/test_bridge.py::test_write_approval_plugin",
        "skip",
        "expects a hook that starts a script; the hooks call the relay over HTTP "
        "(tests/harnesses/copilot_native/test_copilot_native_approvals.py)",
    ),
    MarkerEntry(
        "tests/test_copilot_native_forwarder.py::test_partial_line_not_consumed_until_newline",
        "posix_only",
        "writes its fixture in text mode, so Windows adds a CR the expected offset lacks",
    ),
)


# These modules compare whole readiness or file-mention maps of a host without the Copilot CLI;
# a Windows host, or one with the CLI, adds the built-in agent to them. Their other ACP agents
# are made-up names that upstream reports as ready, so their programs count as installed. Some
# stub ``shutil.which`` with one argument, which the fork's own search cannot call.
_WITHOUT_COPILOT_CLI_MODULES = frozenset(
    {
        "tests/onboarding/test_acp_auth.py",
        "tests/onboarding/test_acp_auth_fork.py",
        "tests/onboarding/test_harness_readiness.py",
        "tests/onboarding/test_native_harnesses_windows_unavailable.py",
        "tests/test_harness_readiness.py",
    }
)


@pytest.fixture(autouse=True)
def _host_without_the_copilot_cli(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = _base_nodeid(request).split("::")[0]
    if module in _WITHOUT_COPILOT_CLI_MODULES:
        from omnigent.onboarding import acp_auth, fork_acp_readiness, fork_copilot_install

        monkeypatch.setattr(fork_copilot_install, "fork_readiness", lambda states: states)
        if _base_nodeid(request).startswith("tests/onboarding/test_acp_auth.py::"):
            mentions = inspect.unwrap(acp_auth.acp_file_mentions_map)
            monkeypatch.setattr(acp_auth, "acp_file_mentions_map", mentions)
        # This module says through ``shutil.which`` which programs there are.
        stubs_which = module == "tests/onboarding/test_harness_readiness.py"
        monkeypatch.setattr(
            fork_copilot_install,
            "copilot_cli_path",
            lambda path=None: shutil.which("copilot") if stubs_which else None,
        )
        monkeypatch.setattr(fork_acp_readiness, "acp_program", lambda command: command)


@pytest.fixture(autouse=True)
def _host_without_npx(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    # Upstream compares the argv as written; with npx installed, Windows starts its full path.
    if _base_nodeid(request) == "tests/inner/test_acp_executor.py::test_quoted_command_argv":
        from omnigent.onboarding import fork_acp_readiness

        monkeypatch.setattr(fork_acp_readiness, "resolve_cli_binary", lambda name, **_kw: None)


@pytest.fixture(autouse=True)
def _upstream_s_rows_of_omni_setup(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Upstream picks rows by number and compares their names, so its module gets upstream's rows
    # (the fork's: tests/cli/test_setup_harness_states_fork.py).
    if _base_nodeid(request).split("::")[0] == "tests/cli/test_configure_models.py":
        from omnigent.onboarding import copilot_auth, copilot_cli_login, fork_copilot_install

        # An SDK that is there has its program, or the fork asks to download it first.
        monkeypatch.setattr(
            fork_copilot_install,
            "copilot_sdk_is_installed",
            lambda: copilot_auth.copilot_sdk_installed(),
        )

        # One test compares upstream's short name in the page header and the row.
        if _base_nodeid(request).endswith(
            "::test_copilot_menu_and_overview_flag_a_selected_provider_without_a_credential"
        ):
            monkeypatch.setattr(copilot_cli_login, "named_setup_texts", lambda *texts: texts)
            monkeypatch.setattr(copilot_cli_login, "named_setup_rows", lambda rows: rows)
            return

        def renamed(rows: list[Any]) -> list[Any]:
            return [
                (row[0], row[1].replace("Copilot", "GitHub Copilot"), *row[2:])
                if row[0] == "copilot"
                else row
                for row in rows
            ]

        monkeypatch.setattr(copilot_cli_login, "named_setup_rows", renamed)


@pytest.fixture(autouse=True)
def _map_without_the_names_windows_refuses(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Upstream compares the whole map (the names: tests/onboarding/test_fork_harness_state.py).
    if _base_nodeid(request).endswith("::test_configured_harness_map_covers_all_spellings"):
        listed = request.module.configured_harness_map
        monkeypatch.setattr(
            request.module, "configured_harness_map", getattr(listed, "__wrapped__", listed)
        )


@pytest.fixture(autouse=True)
def _upstream_s_own_missing_cli(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Upstream compares the spec of an unreadable Codex as declared; the fork's says what was
    # found (covered by tests/onboarding/test_fork_harness_state.py).
    if _base_nodeid(request).endswith(
        "::test_failed_version_probe_does_not_admit_or_cache_a_broken_cli"
    ):
        from omnigent.onboarding import harness_install

        missing = harness_install.missing_harness_cli
        monkeypatch.setattr(harness_install, "missing_harness_cli", inspect.unwrap(missing))
    # So does the refusal of a Codex that is not there.
    if "::test_handle_launch_refuses_unconfigured_harness" in _base_nodeid(request):
        from omnigent.host import connect

        hint = inspect.unwrap(connect.harness_setup_hint)
        monkeypatch.setattr(connect, "harness_setup_hint", hint)
    # The hint of a missing Claude Code names ``omni setup``, which runs the installer.
    if _base_nodeid(request).endswith("::test_claude_setup_hint_names_the_native_installer"):
        from omnigent.onboarding import harness_install

        hint = inspect.unwrap(harness_install.harness_setup_hint)
        monkeypatch.setattr(harness_install, "harness_setup_hint", hint)


# Upstream pins the ``ask`` that Codex does not honour. The fork's answer is covered by
# tests/harnesses/codex_native/test_fork_codex_native_outage.py; these keep checking the rest.
_CODEX_ASKS_IN_AN_OUTAGE = frozenset(
    {
        "tests/harnesses/codex_native/test_codex_native_hook.py::"
        "test_pre_tool_use_fails_closed_when_verdict_unavailable",
        "tests/native/test_native_hook_trailing_relay.py::"
        "test_trailing_relay_without_a_direct_route_fails_closed",
        "tests/native/test_native_hook_trailing_relay.py::"
        "test_inbound_codex_transfer_starts_a_relay_the_hook_then_uses",
    }
)


@pytest.fixture(autouse=True)
def _codex_outage_answer_of_upstream(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    if _base_nodeid(request) in _CODEX_ASKS_IN_AN_OUTAGE:
        from omnigent.harnesses.codex_native import hook
        from omnigent.native import native_policy_hook

        monkeypatch.setattr(hook, "fail_ask_hook_output", native_policy_hook.fail_ask_hook_output)


_COLD_RESUME_500 = (
    "tests/e2e/test_claude_native_cold_resume_items_500_e2e.py::"
    "test_cold_resume_resumes_history_when_large_item_page_500s"
)


@pytest.fixture(autouse=True)
def _cold_resume_stand_in_answers_its_version(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Let the test's ``claude`` answer ``--version``, as upstream's other stand-ins do.

    The fork asks for the version before a start. This stand-in would record the question, and
    the test takes the first record without ``-p`` for the launch.
    """
    if _base_nodeid(request) != _COLD_RESUME_500:
        return
    start = request.module.server_runner

    def start_with_version(root: Path, **options: object) -> object:
        stub = root / "bin" / "claude"
        answer = 'if [ "$1" = "--version" ]; then echo "2.1.333 (Claude Code)"; exit 0; fi\n'
        shebang, script = stub.read_text().split("\n", 1)
        stub.write_text(f"{shebang}\n{answer}{script}")
        return start(root, **options)

    monkeypatch.setattr(request.module, "server_runner", start_with_version)


# Upstream E2E files that start Claude Code through a host with a stand-in older than the fork
# accepts: each names the stand-in, a script or the function that writes it.
_OLD_CLAUDE_STAND_INS = {
    "tests/e2e/test_claude_native_remote_attach_runner_offline_e2e.py": "_claude_stub",
    "tests/e2e_ui/start_session/test_claude_preview_session_config_parity.py": "_CLAUDE_STUB",
    "tests/e2e_ui/start_session/test_native_picker_cli_parity.py": "_CLAUDE_STUB",
}
_STAND_IN_VERSION = re.compile(r"\d+\.\d+\.\d+(?= \(Claude Code\))")


def _reporting_the_minimum(stand_in: str | Callable[[Path], None]) -> object:
    """Return *stand_in* answering ``--version`` with the oldest Claude Code the fork starts."""
    from omnigent.onboarding.fork_harness_minimums import CLAUDE_CODE_MIN_VERSION

    if isinstance(stand_in, str):
        return _STAND_IN_VERSION.sub(CLAUDE_CODE_MIN_VERSION, stand_in)

    def write(path: Path) -> None:
        stand_in(path)
        path.write_text(_reporting_the_minimum(path.read_text()))

    return write


@pytest.fixture(autouse=True, scope="module")
def _old_claude_stand_ins_report_the_minimum(request: pytest.FixtureRequest) -> Iterator[None]:
    # Module scope: it is set up before the module's host rigs write their stand-in.
    name = _OLD_CLAUDE_STAND_INS.get(request.node.nodeid.replace("\\", "/"))
    if name is None:
        yield
        return
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(request.module, name, _reporting_the_minimum(getattr(request.module, name)))
        yield


def _expect_opus_without_the_marker(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """From 2.1.311 Claude Code drops ``[1m]`` where it changes nothing, as on Opus 4.8.

    The window stays 1M. The pin keeps the marker, as a person writes it: only the model the
    test expects back changes, once the session has started with the upstream pin.
    """
    request.getfixturevalue("native_claude_pinned_mock_session")
    pins = request.module._PINNED_CLAUDE_MODELS
    monkeypatch.setitem(pins, "opus", pins["opus"].removesuffix("[1m]"))


def _ask_claude_for_a_million_tokens(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """From 2.1.334 Claude Code summarizes many 1M models near 400K on a gateway by default.

    ``/context`` then shows 400K. Claude's own setting asks for the whole window, and the test
    still fails for a model sized at 200K, which the setting does not raise.
    """
    seed = request.module._seed_claude_first_run

    def seed_with_the_window(claude_dir: Path, workspace: Path) -> None:
        seed(claude_dir, workspace)
        settings = {"env": {"CLAUDE_CODE_AUTO_COMPACT_WINDOW": "1000000"}}
        (claude_dir / "settings.json").write_text(json.dumps(settings), encoding="utf-8")

    monkeypatch.setattr(request.module, "_seed_claude_first_run", seed_with_the_window)


class _ReconnectWording:
    """Playwright assertions that expect Claude Code's newer words for a failed reconnect."""

    def __init__(self, assertions: object) -> None:
        self._assertions = assertions

    def to_contain_text(self, expected: str, **options: object) -> None:
        expected = expected.replace("Failed to reconnect to ", "Couldn't reconnect to ")
        self._assertions.to_contain_text(expected, **options)

    def __getattr__(self, name: str) -> object:
        return getattr(self._assertions, name)


def _expect_the_newer_reconnect_wording(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Claude Code 2.1.337 says "Couldn't reconnect to X"; the panel still shows the failure."""
    expect = request.module.expect
    monkeypatch.setattr(
        request.module, "expect", lambda actual, *args: _ReconnectWording(expect(actual, *args))
    )


def _queue_the_wake_up_answers_apart(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Claude Code also asks the model between turns, and such a request took a scripted answer.

    The last two answers belong to the turn a background shell's exit starts, so they wait
    for the text only that turn carries. An earlier extra request then gets a harmless reply.
    """
    script, configure = request.module._script_turn, request.module.configure_mock_llm
    wake_up = 'Background command "Deploy the swap" completed'

    def script_apart(
        mock_url: str, marker: str, responses: list[dict[str, object]], required_tool: str
    ) -> None:
        script(mock_url, marker, responses[:-2], required_tool)
        configure(mock_url, responses[-2:], match=wake_up, required_tools=[required_tool])

    monkeypatch.setattr(request.module, "_script_turn", script_apart)


# Upstream E2E tests that expect what an older Claude Code did than the fork accepts.
_NEWER_CLAUDE_CODE = {
    "tests/e2e_ui/chat/test_claude_model_picker.py"
    "::test_claude_native_picker_repeated_pins_reach_the_real_terminal": (
        _expect_opus_without_the_marker
    ),
    "tests/e2e_ui/chat/test_claude_native_context_window_pin.py"
    "::test_claude_native_1m_capable_default_model_gets_1m_window": (
        _ask_claude_for_a_million_tokens
    ),
    "tests/e2e_ui/chat/test_claude_native_mcp_panel_controls.py"
    "::test_claude_native_mcp_panel_reconnects_a_server": _expect_the_newer_reconnect_wording,
    "tests/e2e_ui/chat/test_native_claude_tasks.py"
    "::test_plan_tasks_keep_their_order_and_stay_running_through_background_work": (
        _queue_the_wake_up_answers_apart
    ),
}


@pytest.fixture(autouse=True)
def _newer_claude_code_expectations(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    if adapt := _NEWER_CLAUDE_CODE.get(_base_nodeid(request)):
        adapt(request, monkeypatch)


MARKER_ENTRIES = (
    *MARKER_ENTRIES,
    MarkerEntry(
        f"{_COPILOT_EXECUTOR}test_session_restart_on_tools_change",
        "skip",
        "a changed tool set resumes the session, which keeps the conversation "
        "(test_copilot_executor_fork.py)",
    ),
)

# More upstream tests/inner symlink users (_skip_at_the_symlink_call_without_privilege).
_SYMLINK_OR_SKIP_TESTS |= {
    "tests/inner/test_bwrap_symlink_mask_3265.py::test_no_mask_targets_a_symlink",
    "tests/inner/test_cwd_scan.py::test_walker_does_not_follow_symlink_loops",
    "tests/inner/test_os_env_fork.py::TestCopyTree::test_symlinks_are_copied_as_symlinks",
}

# Upstream tests of POSIX quoting and process control. The code reads these flags at call
# time, so they still run on Windows, against the POSIX branch. A target ending in "::" is
# a whole file.
_NATIVE_SHELL = "omnigent.native.shell"
_LOCAL_SERVER_STOP = "tests/host/test_local_server.py::test_stop_local_omnigent_server_"
_POSIX_BRANCH_TESTS: dict[str, tuple[str, ...]] = {
    "tests/test_native_resume_hint.py::": (
        _NATIVE_SHELL,
        "omnigent.native._native_resume_hint",
    ),
    "tests/onboarding/test_openclaw_config.py::test_agent_args_are_shell_quoted": (_NATIVE_SHELL,),
    "tests/onboarding/test_openclaw_config.py::test_command_path_with_spaces_is_shell_quoted": (
        _NATIVE_SHELL,
    ),
    "tests/harnesses/codex_native/app_server/test_router_hooks.py::"
    "test_policy_hook_command_runs_python_isolated": (_NATIVE_SHELL,),
    f"{_LOCAL_SERVER_STOP}waits_for_process_exit": ("omnigent._platform",),
    f"{_LOCAL_SERVER_STOP}escalates_to_sigkill": ("omnigent._platform",),
}


@pytest.fixture(autouse=True)
def _posix_branch_for_upstream_tests(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    if sys.platform != "win32":
        return
    nodeid = _base_nodeid(request)
    file_target = nodeid.split("::", 1)[0] + "::"
    modules = _POSIX_BRANCH_TESTS.get(nodeid) or _POSIX_BRANCH_TESTS.get(file_target, ())
    for module in modules:
        monkeypatch.setattr(f"{module}.IS_WINDOWS", False)
    if nodeid.startswith(_LOCAL_SERVER_STOP):
        monkeypatch.setattr("signal.SIGKILL", 9, raising=False)


# These upstream tests spell signer paths "/private/...", which Windows calls relative.
_ROOTED_SIGNER_PATH_TESTS = frozenset(
    f"tests/inner/test_codex_worker_containment.py::test_signer_readiness_rejects_{case}"
    for case in ("ordinary_egress_rules", "unwrapped_worker")
)


@pytest.fixture(autouse=True)
def _containment_signer_paths_have_a_drive(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    if os.name == "posix" or _base_nodeid(request) not in _ROOTED_SIGNER_PATH_TESTS:
        return
    anchor = Path.cwd().anchor
    monkeypatch.setattr(request.module, "Path", lambda *parts: Path(anchor, *parts))


@pytest.fixture(autouse=True)
def _loader_temp_files_close_before_unlink(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Upstream test_loader unlinks its temp YAML while open, which Windows refuses."""
    if sys.platform != "win32" or not _base_nodeid(request).startswith(
        "tests/inner/test_loader.py::"
    ):
        return

    def closing_at_flush(*args: object, **kwargs: object):
        handle = tempfile.NamedTemporaryFile(*args, **kwargs)  # noqa: SIM115
        flush = handle.flush

        def flush_and_close() -> None:
            flush()
            handle.close()

        handle.flush = flush_and_close
        return handle

    monkeypatch.setattr(
        request.module,
        "tempfile",
        types.SimpleNamespace(**{**vars(tempfile), "NamedTemporaryFile": closing_at_flush}),
    )


# These stage a session home too (mock_codex_session_home).
_CODEX_SESSION_HOME_TESTS |= {
    f"tests/inner/test_codex_worker_containment.py::{name}"
    for name in (
        "test_session_containment_failure_prevents_worker_spawn",
        "test_session_spawns_owned_launcher_and_releases_it",
        "test_spawn_failure_releases_launcher_and_private_home",
    )
}


MARKER_ENTRIES = (
    *MARKER_ENTRIES,
    MarkerEntry(
        "tests/inner/test_claude_router_hook.py::"
        "test_rejection_diagnostics_never_echo_the_advertisement[http://127.0.0.1:9000/-4194303]",
        "posix_only",
        "needs a POSIX pid liveness probe",
    ),
)


# Upstream's fakes of ``gh`` are shell scripts that a bare ``bash`` runs.
MARKER_ENTRIES = (
    *MARKER_ENTRIES,
    *_posix_only(
        "tests/benchmarks/test_ui_workflow.py::",
        _HM_BARE_BASH,
        "test_detect_ui_benchmark_changes",
        "test_detect_without_complete_file_list",
    ),
)


# ``omni copilot`` starts the terminal here. Without the skip these start a real server and host.
_COPILOT_STARTS_THE_TERMINAL = (
    "expects the chat without a terminal; `omni copilot` starts GitHub Copilot in the terminal "
    "(tests/test_fork_copilot_command.py)"
)
MARKER_ENTRIES = (
    *MARKER_ENTRIES,
    *(
        MarkerEntry(test, "skip", _COPILOT_STARTS_THE_TERMINAL)
        for test in (
            "tests/cli/test_cli.py::test_copilot_command_forwards_to_run_on_the_copilot_harness",
            "tests/cli/test_cli.py::test_copilot_command_rejects_explicit_harness",
            "tests/cli/test_cli.py::"
            "test_copilot_command_without_sdk_names_the_extra_instead_of_launching",
            "tests/cli/test_cli.py::"
            "test_copilot_command_without_sdk_is_rejected_even_with_a_remote_server"
            "[shorthand-only]",
            "tests/cli/test_cli.py::"
            "test_copilot_command_without_sdk_is_rejected_even_with_a_remote_server"
            "[positional-agent]",
            "tests/cli/test_cli.py::"
            "test_copilot_command_answers_help_and_is_rostered_as_a_harness",
            "tests/cli/test_cli.py::"
            "test_dispatch_native_terminal_harness_launches_registered_wrapper"
            "[copilot-native-omnigent.harnesses.copilot_native.main.run_copilot_native-"
            "expected_extra10]",
            "tests/e2e/test_copilot_cli_launcher_e2e.py::"
            "test_copilot_without_sdk_reports_the_missing_extra_before_booting",
        )
    ),
)


# These tests of the size limit name the Claude project with backslashes. Claude Code writes
# / on Windows too, and the product looks there (test_bridge_patches_windows.py).
_BACKSLASH_PROJECT_TESTS = frozenset(
    {
        "tests/runner/test_live_mcp_routes.py"
        "::test_claude_native_rejects_oversized_saved_inventory",
        "tests/server/integration/test_session_mcp_authorization.py"
        "::test_live_mcp_forwards_persisted_inventory_overflow",
    }
)


@pytest.fixture(autouse=True)
def _projects_named_with_backslashes(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    if sys.platform == "win32" and _base_nodeid(request) in _BACKSLASH_PROJECT_TESTS:
        from omnigent.harnesses.claude_native import mcp_controls

        named = mcp_controls.claude_project_config_key.__fork_original__
        monkeypatch.setattr(mcp_controls, "claude_project_config_key", named)


@pytest.fixture(autouse=True)
def _time_for_a_refused_connection(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Windows tries a closed loopback port for 2 s, all that this hang guard allows."""
    if sys.platform == "win32" and _base_nodeid(request) == (
        "tests/server/integration/test_codex_model_change_after_idle_reap.py"
        "::test_codex_dead_backend_recovery_startup_timeout_keeps_settings"
    ):
        budget = request.module.budget
        monkeypatch.setattr(request.module, "budget", lambda seconds: budget(seconds) + 8)


def _keep_the_real_claude_file_out_of_tests() -> None:
    """Write to a scratch file what a launch under test adds to the developer's ``.claude.json``.

    Upstream isolates the home with ``HOME`` or not at all, and every trusted test folder
    stayed in the real file.
    """
    from omnigent import windows_file_locks

    write = windows_file_locks.write_json_with_retry

    @functools.wraps(write)
    def write_json_with_retry(path: Path, payload: object) -> None:
        if Path(path) in (_REAL_HOME / ".claude.json", _REAL_HOME / ".claude" / ".config.json"):
            path = _SCRATCH_CONFIG.with_name("claude.json")
            path.parent.mkdir(parents=True, exist_ok=True)
        write(path, payload)

    windows_file_locks.write_json_with_retry = write_json_with_retry


if os.name == "nt":
    _keep_the_real_claude_file_out_of_tests()


_STARTED = time.time()


@pytest.hookimpl(trylast=True)
def pytest_sessionfinish(session: pytest.Session) -> None:
    """Stop what the tests' own servers and runners left running on Windows.

    A server or runner that a test ends there dies at once, without stopping its children.
    """
    folder = getattr(getattr(session.config, "_tmp_path_factory", None), "_basetemp", None)
    if os.name == "nt" and folder is not None:
        from tests._helpers.windows_orphans import stop_processes_of

        for name in stop_processes_of(folder, since=_STARTED):
            print(f"\nstopped a process a test left running: {name}", file=sys.stderr)


# These fake what Linux or macOS says about port 6767, where nothing listens. On Windows a free
# port is refused before that answer counts (tests/host/test_windows_local_server_listener.py).
_FAKED_LISTENER_TESTS = frozenset(
    f"tests/host/test_local_server_reuse_owner.py::test_{name}"
    for name in (
        "our_ipv4_listener_ignores_a_foreign_dual_stack_wildcard",
        "unrelated_rows_are_ignored",
        "without_proc_the_recorded_pid_must_hold_the_listener",
        "windows_keeps_probe_only_reuse",
    )
)


@pytest.fixture(autouse=True)
def _own_listener_for_faked_ports(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    if sys.platform == "win32" and _base_nodeid(request) in _FAKED_LISTENER_TESTS:
        from omnigent.host import windows_local_server

        monkeypatch.setattr(
            windows_local_server, "_loopback_listeners", lambda *_args: {os.getpid()}
        )


# Windows checks the ACL of the hand-over folder (tests/host/test_windows_session_env.py).
MARKER_ENTRIES = (
    *MARKER_ENTRIES,
    *_posix_only(
        "tests/host/test_session_env.py::",
        "expects the refusal of forwarded variables that Windows had",
        "test_windows_launch_refuses_values_before_writing_any",
        "test_windows_daemon_ignores_and_removes_a_handoff_it_cannot_verify",
    ),
    *_posix_only(
        "tests/host/test_session_env.py::",
        "makes the hand-over folder private by its POSIX mode only",
        "test_consume_ignores_a_handoff_left_by_an_earlier_cli",
        "test_any_daemon_launch_removes_expired_handoffs_of_other_sessions",
        "test_consume_ignores_a_malformed_handoff",
    ),
)


# Windows refuses Pi, Qwen Code and the OpenCode terminal (native/windows_harness_gate.py);
# tests/onboarding/test_native_harness_gate_windows.py checks the refusal.
_REFUSED_HARNESS = "expects a harness that Windows refuses to be found, ready or launched"
_REFUSED_HARNESS_CODE = "runs POSIX code of a harness that Windows refuses"
MARKER_ENTRIES = (
    *MARKER_ENTRIES,
    *_posix_only(
        "tests/test_harness_readiness.py::",
        _REFUSED_HARNESS,
        "test_pi_harnesses_gate_on_pi_cli",
        "test_configured_harness_map_exposes_pi_native",
        "test_configured_harness_map_pi_installed_no_provider_needs_auth",
        "test_configured_harness_map_pi_installed_with_provider_ready",
    ),
    *_posix_only(
        "tests/onboarding/test_harness_readiness.py::",
        _REFUSED_HARNESS,
        "test_cli_harness_configured_only_when_binary_installed[pi]",
        "test_opencode_ready_without_provider_credentials",
        "test_opencode_ready_via_bedrock_profile_without_stored_login",
        "test_opencode_ready_via_aws_credential_env_without_stored_login",
        "test_auth_aware_native_harness_launch_gate_stays_binary_only",
    ),
    *_posix_only(
        "tests/test_native_wrappers_shared.py::",
        _REFUSED_HARNESS,
        "test_run_native_requires_a_server[pi]",
        "test_run_native_checks_tmux_before_anything_else[pi]",
        "test_run_native_generates_spec_and_delegates[pi]",
        "test_run_native_accepts_the_deprecated_args_alias[pi]",
    ),
    *_posix_only(
        "tests/",
        _REFUSED_HARNESS_CODE,
        "harnesses/pi_native/test_pi_native_credentials.py::"
        "test_run_auth_command_undecodable_output_is_a_failed_mint",
        "harnesses/pi_native/test_pi_native_credentials.py::"
        "test_inline_databricks_gateway_failed_token_mint_keeps_the_provider",
        "inner/test_pi_claude_plugins.py::"
        "test_unusable_metadata_is_skipped_without_blocking[package-symlink]",
        "inner/test_pi_executor.py::test_models_json_attributes_only_unity_gateway_providers",
        "inner/test_pi_mcp.py::test_missing_pi_config_gets_host_servers_from_every_harness",
        "inner/test_pi_prompt_context.py::test_real_pi_adds_workspace_context_after_inline_prompt",
        "spec/test_pi_skill_sources.py::"
        "test_real_pi_resource_probe_discovers_sources_precedence_exclusions_and_packages",
        "spec/test_pi_skill_sources.py::"
        "test_real_pi_resource_probe_reports_invalid_settings_and_unreadable_skills_as_warnings",
        "spec/test_pi_skill_sources.py::"
        "test_real_pi_resource_probe_honors_relative_pi_coding_agent_dir",
        "test_pi_native_model_scope.py::test_installed_resolver_contract",
        "runner/test_opencode_launch_config.py::"
        "test_cold_boot_agents_md_ends_with_the_session_instructions",
        "test_opencode_native_provider.py",
        "test_opencode_native_policy_headers_file.py::PolicyRelayOnlyTest::"
        "test_switch_removes_a_headers_file_from_an_earlier_launch",
        "test_opencode_native_policy_headers_file.py::PolicyHeadersFileTest::"
        "test_no_headers_removes_an_earlier_file",
        "test_opencode_native_policy_headers_file.py::PolicyHeadersFileTest::"
        "test_rewrite_replaces_the_previous_headers",
    ),
)


# Upstream files and tests that use a refused harness as an example of any harness.
_APP_NATIVE = "tests/runner/test_app_sessions_native_"
_REFUSED_HARNESS_AS_EXAMPLE = frozenset(
    {
        "tests/runner/test_agent_start_gate_deny_capable_policy.py",
        "tests/host/test_connect.py::test_handle_launch_refuses_unconfigured_harness",
        *(
            f"tests/onboarding/test_harness_install.py::{name}"
            for name in (
                "test_missing_harness_cli_lets_a_slow_kimi_through_sub_agent_dispatch",
                "test_antigravity_native_aliases_require_agy_cli",
                "test_setup_hint_defaults_to_omnigent_setup",
                "test_missing_harness_cli_present_returns_none",
                "test_missing_harness_cli_absent_returns_spec",
            )
        ),
        f"{_APP_NATIVE}terminals_autocreate.py::"
        "test_first_launch_and_relaunch_read_the_latest_session_instructions",
        f"{_APP_NATIVE}terminals_autocreate.py::"
        "test_native_launch_arms_resolve_agent_spec_for_terminal",
        f"{_APP_NATIVE}terminals_runtime.py::test_create_session_threads_workspace_to_pi_cwd",
        f"{_APP_NATIVE}terminals_runtime.py::"
        "test_create_session_threads_runner_workspace_to_pi_cwd_when_session_workspace_missing",
        *(
            f"{_APP_NATIVE}workflow_init.py::{name}"
            for name in (
                "test_launch_adapters_forward_expected_kwarg_subset",
                "test_launch_native_terminal_creates_when_absent",
                "test_launch_native_terminal_force_recreate_tears_down_existing",
                "test_launch_native_terminal_publishes_start_error_on_failure",
                "test_launch_native_terminal_publishes_model_outside_allowlist_without_stack",
                "test_launch_native_terminal_resolves_spec_lazily_only_on_create",
                "test_launch_native_terminal_build_context_enriches_only_on_create",
                "test_launch_native_terminal_reraise_propagates_without_error_event",
                "test_create_session_spawns_the_snapshot_harness_override",
                "test_message_turn_resolves_the_recorded_harness_override",
            )
        ),
    }
)


@pytest.fixture(autouse=True)
def _start_the_example_harness_on_windows(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    test = _base_nodeid(request)
    if sys.platform == "win32" and _REFUSED_HARNESS_AS_EXAMPLE & {test, test.split("::")[0]}:
        from omnigent.native import windows_harness_gate

        monkeypatch.setattr(windows_harness_gate, "IS_WINDOWS", False)


MARKER_ENTRIES = (
    *MARKER_ENTRIES,
    *_posix_only(
        "tests/spaces/test_space_preview.py::",
        "starts the preview with `python -I`, which ignores the UTF-8 mode that an agent's "
        "shell inherits from the Windows host",
        "test_a_setup_error_is_one_clear_message_with_exit_2",
        "test_a_malformed_failure_rule_is_refused_before_any_browser_work",
        "test_an_empty_render_matrix_is_refused_before_any_browser_work",
    ),
    *_posix_only(
        "tests/harnesses/claude_native/test_claude_native_diagnostics_integration.py::",
        "Claude's debug log is not captured on Windows",
        "test_shared_and_cli_launch_arguments_opt_in_to_owned_debug_file[shared-true]",
        "test_shared_and_cli_launch_arguments_opt_in_to_owned_debug_file[cli-true]",
        "test_cli_launch_failure_drains_diagnostics_and_preserves_original_error",
    ),
    MarkerEntry(
        "tests/factory/test_role_launch.py::"
        "test_native_default_is_explicit_or_refused[copilot-native]",
        "skip",
        "deliberate on every OS: the fork runs Factory roles in the Copilot terminal "
        "(covered by tests/server/test_fork_copilot_started_modes.py)",
    ),
)


_FULL_HISTORY_TESTS = frozenset(
    {
        "tests/scripts/test_fork_release_tooling.py::"
        "test_the_named_upstream_tests_exist_in_the_release_the_fork_builds_on",
        "tests/scripts/test_fork_release_tooling.py::"
        "test_every_windows_test_file_runs_in_exactly_one_part",
        "tests/test_fork_no_public_docs.py::test_repository_has_no_fork_documentation",
    }
)


@pytest.fixture(autouse=True)
def _skip_without_the_upstream_release_in_a_shallow_checkout(
    request: pytest.FixtureRequest,
) -> None:
    """Upstream's CI checks out one commit; the fork's own jobs run these with all of them."""
    if _base_nodeid(request) not in _FULL_HISTORY_TESTS:
        return
    shallow = subprocess.run(
        ["git", "rev-parse", "--is-shallow-repository"],
        cwd=Path(__file__).parent,
        capture_output=True,
        text=True,
    )
    if shallow.stdout.strip() == "true":
        pytest.skip("compares with the upstream release, which a shallow checkout does not have")


def _copilot_check_can_read_the_bare_executor(
    module: types.ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The fork reads the agent's command and refuses an executor without one."""
    from omnigent.inner.acp_executor import AcpAgentConfig, AcpExecutor

    def acp_spawn_env() -> dict[str, str]:
        config = AcpAgentConfig("agent --acp")
        executor = module._bare(AcpExecutor, _config=config, _argv=config.command.split())
        return executor._build_spawn_env()

    monkeypatch.setitem(module.SPAWN_ENV_BUILDERS, "acp", acp_spawn_env)


def _expect_the_fork_to_unfile_the_sessions(
    module: types.ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Leave out the statement that unfiles a deleted project's sessions."""
    recorded = module.recorded_statements

    @contextlib.contextmanager
    def upstreams_statements(**options: object) -> Iterator[list[str]]:
        with recorded(**options) as statements:
            yield statements
        ours = [s for s in statements if s.startswith("UPDATE omnigent_conversation_metadata ")]
        assert len(ours) == 1, ours
        statements.remove(ours[0])

    monkeypatch.setattr(module, "recorded_statements", upstreams_statements)


def _expect_uv_to_start_the_reference_policy_hook(
    module: types.ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Windows has no ``python3`` but the Store's stand-in, so the fork's hook runs through uv."""

    class HookFileOfUpstream(Path):
        def read_text(self, *args: str | None, **options: str | None) -> str:
            text = super().read_text(*args, **options)
            if self.name != ".pre-commit-config.yaml":
                return text
            script = "dev/lint/lint_reference_policy.py"
            assert f"entry: uv run python {script}" in text
            return text.replace(f"uv run python {script}", f"python3 {script}")

    monkeypatch.setattr(module, "Path", HookFileOfUpstream)


def _accept_the_claude_code_of_upstream(
    module: types.ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its ``claude`` is older than the fork starts, and the test reads that version back."""
    from omnigent._fork import harness_state

    minimum = module.hi._HARNESS_INSTALL[module.ANTHROPIC_FAMILY].min_version
    monkeypatch.setattr(harness_state, "CLAUDE_CODE_MIN_VERSION", minimum)


def _publish_claude_idle_without_the_hold(
    _module: types.ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its transcript marks no reply as ended and never shows the prompts it announces."""
    from omnigent._fork.claude_native_turn_end import ClaudeIdleHold

    monkeypatch.setattr(ClaudeIdleHold, "holds", lambda *_args: False)


def _have_no_claude_code_on_the_host(
    module: types.ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It means a host without a CLI; the fork holds a ``claude`` of the host to a minimum."""
    from omnigent.onboarding import harness_install

    monkeypatch.setattr(harness_install, "harness_cli_binary", lambda _key: None)


def _find_a_program_at_the_made_up_codex_path(
    _module: types.ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The fork passes over a configured path without a program, and this one is made up."""
    from omnigent._platform import resolve_cli_binary
    from omnigent.inner import codex_windows

    made_up = "/usr/local/bin/codex"
    monkeypatch.setattr(
        "omnigent._platform.resolve_cli_binary",
        lambda binary, **options: (
            binary if binary == made_up else resolve_cli_binary(binary, **options)
        ),
    )
    monkeypatch.setattr(codex_windows, "prefer_native_codex_exe", lambda path, **_options: path)


def _count_a_codex_that_cannot_start(
    _module: types.ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The fork passes over a path that cannot start, and this stand-in never has to."""
    monkeypatch.setattr("omnigent._platform.resolve_cli_binary", lambda binary, **_options: binary)


def _let_a_slow_claude_code_or_codex_through(
    _module: types.ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Upstream launches unverified; the fork refuses (``test_fork_harness_state.py``)."""
    from omnigent.onboarding import fork_harness_state

    monkeypatch.setattr(fork_harness_state, "version_refusal", lambda _harness: None)


def _launch_as_upstream_on_a_slow_claude_code(
    module: types.ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Also with upstream's limit; the fork's launch waits less, to answer the server in time."""
    from omnigent._fork import harness_state

    _let_a_slow_claude_code_or_codex_through(module, monkeypatch)
    budget = module.READINESS_CLI_PROBE_TIMEOUT_S
    assert budget > harness_state.LAUNCH_PROBE_TIMEOUT_S
    monkeypatch.setattr(harness_state, "LAUNCH_PROBE_TIMEOUT_S", budget)


def _expect_file_mentions_of_the_built_in_copilot(
    _module: types.ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every host also reports the built-in Copilot agent, with its program or without."""
    read = httpx.Response.json

    def without_the_built_in_agent(self: httpx.Response, **options: Any) -> Any:
        body = read(self, **options)
        for row in body.get("hosts", [body]):
            if mentions := row.get("workspace_file_mentions"):
                assert mentions.pop("acp:copilot-cli") is True
        return body

    monkeypatch.setattr(httpx.Response, "json", without_the_built_in_agent)


def _expect_the_mcp_switches_of_claude_and_codex(
    _module: types.ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The fork releases Copilot's switches with theirs: always there, next to upstream's two."""
    from omnigent.server.host_registry import HostRegistry

    read = HostRegistry.mcp_disabled_servers_active_harnesses

    def without_copilot(self: HostRegistry) -> list[str] | None:
        active = read(self)
        if active is not None:
            active.remove("copilot")
        return active

    monkeypatch.setattr(HostRegistry, "mcp_disabled_servers_active_harnesses", without_copilot)


def _count_the_launch_hooks_of_claude_and_codex(
    module: types.ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Copilot's forms have hooks of their own, which tests/test_fork_copilot_assets.py starts."""
    upstream = dict(module.HARNESS_EXECUTORS)
    assert upstream.pop("copilot")
    monkeypatch.setattr(module, "HARNESS_EXECUTORS", upstream)


def _expect_the_efforts_of_copilots_first_sdk(
    module: types.ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The fork's SDK takes every effort of the Copilot program, ``minimal`` and ``none`` too."""
    assert "minimal" in module._resolve_reasoning_effort.__globals__["COPILOT_EFFORTS"]
    monkeypatch.setitem(
        module._resolve_reasoning_effort.__globals__,
        "COPILOT_EFFORTS",
        frozenset({"low", "medium", "high", "xhigh"}),
    )


def _give_copilot_no_sender_notice(
    module: types.ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The fork tells Copilot's SDK who wrote a message of a shared chat, as it does for Claude."""
    deliver = module.runner_message_content

    def as_typed(content: Any, sender: Any, harness: str) -> Any:
        delivered = deliver(content, sender, harness)
        if harness == "copilot":
            assert delivered.pop(0 if delivered[0] not in content else -1) not in content
        return delivered

    monkeypatch.setattr(module, "runner_message_content", as_typed)


def _leave_out_the_copilot_sdk(module: types.ModuleType, monkeypatch: pytest.MonkeyPatch) -> None:
    """The fork's Copilot SDK reads files by path too, as Claude's does."""
    declared = dict(module.harness_capabilities())
    assert declared.pop("copilot").workspace_file_mentions
    monkeypatch.setattr(module, "harness_capabilities", lambda: declared)


def _give_copilot_no_restart_notice(
    _module: types.ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The fork tells a Copilot session about a restart of its host, as it does for the others."""
    from omnigent.runtime import host_restart

    assert "copilot" in host_restart._NOTICE_HARNESSES
    kept = frozenset(host_restart._NOTICE_HARNESSES) - {"copilot"}
    monkeypatch.setattr(host_restart, "_NOTICE_HARNESSES", kept)


def _leave_out_what_fills_copilots_context_ring(
    module: types.ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A Copilot turn also reports its model and context, and cached tokens are not new input."""
    run = module.CopilotExecutor.run_turn

    async def run_turn(self: Any, *args: Any, **kwargs: Any) -> Any:
        async for event in run(self, *args, **kwargs):
            if isinstance(event, module.TurnComplete) and event.usage:
                assert event.usage.pop("context_tokens") > 0
                assert event.usage.pop("model") == "claude-haiku-4.5"
                counts = event.usage
                counts["input_tokens"] = counts["total_tokens"] - counts["output_tokens"]
            yield event

    monkeypatch.setattr(module.CopilotExecutor, "run_turn", run_turn)


def _encode_copilots_pictures_as_text(
    _module: types.ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The fork hands Copilot a tool's picture as a picture, as Claude and Codex get it."""
    from omnigent.inner import copilot_executor

    encode = copilot_executor._encode_tool_result
    monkeypatch.setattr(
        copilot_executor, "_encode_tool_result", getattr(encode, "__wrapped__", encode)
    )


# Upstream tests that pin what the fork changes on purpose on every platform: a file or one of
# its tests, with the change it is told about and a text that the change relies on.
_TOLD_ABOUT_THE_FORK: dict[
    str, tuple[Callable[[types.ModuleType, pytest.MonkeyPatch], None], str]
] = {
    "tests/test_agent_spawn_env_canary.py": (
        _copilot_check_can_read_the_bare_executor,
        "return _bare(AcpExecutor)._build_spawn_env()",
    ),
    "tests/server/test_factory_lifecycle.py::test_default_project_delete_keeps_its_statements": (
        _expect_the_fork_to_unfile_the_sessions,
        "with recorded_statements(engines=[engine]) as statements:",
    ),
    "tests/server/test_factory_lifecycle.py::test_project_delete_reads_table_readiness_once": (
        _expect_the_fork_to_unfile_the_sessions,
        "with recorded_statements(engines=[engine]) as statements:",
    ),
    "tests/dev/lint/test_lint_reference_policy.py::test_hook_and_ci_enforce_policy": (
        _expect_uv_to_start_the_reference_policy_hook,
        '(root / ".pre-commit-config.yaml").read_text()',
    ),
    "tests/onboarding/test_harness_probe_deleted_cwd.py::"
    "test_missing_harness_cli_survives_deleted_daemon_cwd": (
        _accept_the_claude_code_of_upstream,
        'print("2.1.268 (Claude Code)")',
    ),
    "tests/runner/test_subagent_model_inheritance.py": (
        _have_no_claude_code_on_the_host,
        "CLI-less test env",
    ),
    "tests/test_harness_readiness.py::test_sdk_and_unknown_harnesses_still_fail_open": (
        _have_no_claude_code_on_the_host,
        "even with no CLI installed",
    ),
    "tests/runner/test_resource_registry.py::"
    "test_stop_leaving_only_a_background_shell_settles_a_working_report": (
        _publish_claude_idle_without_the_hold,
        '\'{"type": "assistant", "message": {"content": []}}\\n\'',
    ),
    "tests/inner/test_codex_harness.py::test_executor_factory_reads_env_vars": (
        _find_a_program_at_the_made_up_codex_path,
        'monkeypatch.setenv("HARNESS_CODEX_PATH", "/usr/local/bin/codex")',
    ),
    "tests/inner/test_codex_harness.py::test_child_model_provider_matches_the_executor_route": (
        _count_a_codex_that_cannot_start,
        'codex.write_text("#!/bin/sh\\n")',
    ),
    "tests/runtime/test_provider_spawn_env.py::"
    "test_codex_spec_databricks_auth_routes_via_synthesized_provider": (
        _count_a_codex_that_cannot_start,
        '"OMNIGENT_CODEX_PATH": "/bin/true"',
    ),
    "tests/host/test_connect.py::"
    "test_handle_launch_bound_preflight_waits_only_the_readiness_probe_budget": (
        _launch_as_upstream_on_a_slow_claude_code,
        "assert probe_timeouts == [READINESS_CLI_PROBE_TIMEOUT_S]",
    ),
    "tests/onboarding/test_harness_readiness.py::"
    "test_timed_out_version_probe_reports_cli_unresponsive_and_passes_launch_gates": (
        _let_a_slow_claude_code_or_codex_through,
        "assert harness_is_configured(harness) is True, harness",
    ),
    "tests/e2e/test_acp_workspace_file_mentions_e2e.py::"
    "test_host_advertises_and_updates_acp_workspace_file_mentions": (
        _expect_file_mentions_of_the_built_in_copilot,
        'assert list_row["workspace_file_mentions"] == expected_initial',
    ),
    "tests/server/test_host_registry.py::"
    "test_mcp_launch_activation_defaults_closed_and_reads_gate_per_launch": (
        _expect_the_mcp_switches_of_claude_and_codex,
        'registry.mcp_disabled_servers_active_harnesses() == ["claude", "codex"]',
    ),
    "tests/server/test_app.py::test_mcp_launch_gate_and_hidden_info": (
        _expect_the_mcp_switches_of_claude_and_codex,
        'enabled = ["claude", "codex"]',
    ),
    "tests/test_mcp_disabled_servers_coverage.py::"
    "test_every_supported_executor_has_exactly_one_launch_hook": (
        _count_the_launch_hooks_of_claude_and_codex,
        "assert calls == Counter(dict.fromkeys(listed, 1))",
    ),
    "tests/test_harness_capabilities.py::"
    "test_workspace_file_mentions_cover_native_agents_and_claude_sdk": (
        _leave_out_the_copilot_sdk,
        'assert declared == {agent.harness for agent in native_agents()} | {"claude-sdk"}',
    ),
    "tests/server/routes/test_message_sender_context.py::"
    "test_harnesses_without_notice_support_get_the_message_as_typed": (
        _give_copilot_no_sender_notice,
        "assert delivered == typed",
    ),
    "tests/runtime/test_prompt.py::test_restart_notice_excludes_copilot": (
        _give_copilot_no_restart_notice,
        'assert notices.instructions("example-session") == ()',
    ),
    "tests/inner/test_copilot_executor.py::test_resolve_reasoning_effort": (
        _expect_the_efforts_of_copilots_first_sdk,
        'ExecutorConfig(extra={"reasoning_effort": "minimal"})) is None',
    ),
    "tests/inner/test_copilot_executor.py::test_run_turn_streams_text_reasoning_and_usage": (
        _leave_out_what_fills_copilots_context_ring,
        "assert completes[0].usage == {",
    ),
    "tests/inner/test_copilot_executor.py::"
    "test_run_turn_usage_accumulates_cache_read_write_through_events": (
        _leave_out_what_fills_copilots_context_ring,
        "assert completes and completes[0].usage == {",
    ),
    "tests/inner/test_copilot_executor.py::test_image_tool_dispatch_preserves_text_and_status": (
        _encode_copilots_pictures_as_text,
        "assert result.text_result_for_llm == output",
    ),
}


@pytest.fixture(autouse=True)
def _tell_upstream_tests_about_the_fork(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    nodeid = _base_nodeid(request)
    told = _TOLD_ABOUT_THE_FORK.get(nodeid) or _TOLD_ABOUT_THE_FORK.get(nodeid.split("::")[0])
    if told is not None:
        told[0](request.module, monkeypatch)


MARKER_ENTRIES = (
    *MARKER_ENTRIES,
    *(
        MarkerEntry(
            f"tests/onboarding/test_harness_install.py::{name}",
            "skip",
            "deliberate on every OS: the fork raises the oldest supported Codex "
            "(covered by tests/onboarding/test_fork_harness_minimums.py)",
        )
        for name in (
            "test_versioned_specs_declare_bounds[openai-0.137.0-None]",
            "test_the_codex_launch_floor_accepts_the_ci_pinned_cli",
        )
    ),
    MarkerEntry(
        "tests/harnesses/codex_native/test_codex_native_logging_env.py::"
        "test_app_server_start_respects_logging_opt_in_and_operator_passthrough",
        "posix_only",
        "a Windows start names the session's own temp folder in the environment (covered by "
        "tests/harnesses/codex_native/test_windows_app_server_windows.py)",
    ),
)
