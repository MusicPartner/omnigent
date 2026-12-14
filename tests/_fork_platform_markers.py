"""Fork-owned platform markers applied by node id, keeping upstream test files untouched.

Each entry marks a whole file (no ``::``), one test (``file::[Class::]name``), one
parametrized case (``file::name[id]``) or every test in a class (``file::Class``).
"""

from __future__ import annotations

import contextlib
import functools
import os
import shutil
import subprocess
import sys
from collections.abc import Generator, Iterator
from pathlib import Path
from typing import NamedTuple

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
    "Windows registers plugin commands through a generated Pi extension, "
    "not prompt files (tests/inner/test_pi_plugin_commands_windows.py)"
)
_WINDOWS_EXPANDUSER = "Windows expanduser reads USERPROFILE and never rejects ~user"
_WINDOWS_CODEX_STOP = (
    "Windows Codex stop tears the app server down instead of sending turn/interrupt "
    "(covered by tests/runner/test_native_interrupt_runner_fork.py)"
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
        "tests/inner/test_copilot_executor.py::test_permission_policy_input_name_and_args",
        "posix_only",
        "Windows names a Copilot shell request PowerShell and adds its command "
        "(covered by tests/inner/test_copilot_executor_windows.py)",
    ),
    MarkerEntry(
        "tests/inner/test_acp_executor.py::test_extract_tool_call_prefers_title",
        "posix_only",
        "Windows names an ACP execute request PowerShell "
        "(covered by tests/inner/test_acp_executor_windows.py)",
    ),
    MarkerEntry(
        "tests/inner/test_copilot_executor.py::test_permission_policy_deny_rejects_native_tool",
        "posix_only",
        "Windows names a Copilot shell request PowerShell and adds its command "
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
    import tempfile

    conftest = sys.modules.get("tests.conftest") or sys.modules.get("conftest")
    current = getattr(conftest, "_TEST_HARNESS_TMP_PARENT", None)
    if current is None or Path(current).parent != Path(Path(current).anchor) / "tmp":
        return
    relocated = Path(tempfile.mkdtemp(prefix="omni-h-")).resolve()
    os.environ["OMNIGENT_HARNESS_TMP_PARENT"] = str(relocated)
    conftest._TEST_HARNESS_TMP_PARENT = relocated  # type: ignore[union-attr]
    shutil.rmtree(current, ignore_errors=True)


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


if os.name == "nt":
    _isolate_windows_profile()
    _harness_tmp_in_temp_dir()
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


# Captured at import, before any test points HOME at a fake home.
_REAL_HOME = Path.home().resolve()
_REAL_HOME_SKILL_DIRS = frozenset(
    _REAL_HOME / dotdir / "skills" for dotdir in (".agents", ".claude")
)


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


# Upstream tests of the exec launcher's own mechanics (env pruning, markers, hardlink and
# workspace rules). Without the native asset (W-066/W-067) the launcher fails closed (W-106),
# so these opt into the .cmd launcher; tests of the default selection are not listed.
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


# Upstream hook-deadline tests script clocks and servers around Claude's default 600 s
# hook timeout; the fork's day-long timeout (policy_hook_timeout) would move that deadline.
_DEFAULT_HOOK_TIMEOUT_TESTS = (
    "tests/test_native_policy_hook.py::",
    "tests/harnesses/claude_native/test_claude_native_hook.py::",
    "tests/harnesses/claude_native/test_claude_native_bridge.py::",
    "tests/harnesses/claude_native/test_claude_native_hook_fork.py::",
    "tests/harnesses/claude_native/test_claude_native_bridge_fork.py::",
)


@pytest.fixture(autouse=True)
def _default_claude_hook_timeout_for_upstream_deadline_tests(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Run upstream hook-deadline tests against Claude's default 600 s hook timeout."""
    nodeid = request.node.nodeid.replace("\\", "/")
    if not any(nodeid.startswith(prefix) for prefix in _DEFAULT_HOOK_TIMEOUT_TESTS):
        return
    from omnigent.harnesses.claude_native import bridge, hook

    monkeypatch.setattr(bridge, "_CLAUDE_POLICY_HOOK_TIMEOUT_S", 600.0)
    monkeypatch.setattr(hook, "_CLAUDE_POLICY_HOOK_TIMEOUT_S", 600.0)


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
    import asyncio
    import types

    module = request.module
    real_sleep = asyncio.sleep

    async def sleep_with_floor(delay, *args, **kwargs):
        # Only the helper's settle wait (0.3 s) is lengthened; poll waits stay short.
        if delay == 0.3:
            delay = _FORWARDER_SETTLE_FLOOR_S
        return await real_sleep(delay, *args, **kwargs)

    shim = types.SimpleNamespace(
        **{name: getattr(asyncio, name) for name in dir(asyncio) if not name.startswith("__")}
    )
    shim.sleep = sleep_with_floor
    monkeypatch.setattr(module, "asyncio", shim)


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


# These upstream tests drive the bridge through a fake terminal that already shows a ready
# prompt, in a bridge directory that has no prompt-ready marker. The fork's first-delivery
# gate would wait for a prompt the fake never repaints (and skip the occupied-input restore),
# so they run as a terminal whose first prompt is already behind it. The first-delivery gate is
# covered by tests/harnesses/claude_native/test_bridge_patches_windows.py.
_FIRST_DELIVERY_DONE_FILES = frozenset(
    f"tests/harnesses/claude_native/{name}"
    for name in (
        "test_claude_native_delivery_logging.py",
        "test_claude_native_exit_on_escape_dialogs.py",
        "test_claude_native_prompt_refusal_typed.py",
        "test_claude_native_shell_mode_draft.py",
        "test_input_guard_diagnostics.py",
        "test_claude_native_slow_ready.py",
    )
)


@pytest.fixture(autouse=True)
def _first_delivery_already_done(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Treat every bridge directory as one whose Claude prompt was already seen."""
    if _base_nodeid(request).partition("::")[0] not in _FIRST_DELIVERY_DONE_FILES:
        return
    from omnigent.harnesses.claude_native import windows_bridge

    # ``bridge_dir / "."`` is the bridge directory itself, which always exists.
    monkeypatch.setattr(windows_bridge, "PROMPT_READY_FILE", ".")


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
_CN_ENV_WRAPPER_ARGS = (
    "asserts the launch spec is the POSIX env wrapper; Windows carries the env removals "
    "in the terminal spec (covered by test_claude_env_unset_windows.py)"
)
_CN_ENV_WRAPPER = (
    "runs the launch through the POSIX env command, which Windows does not have; "
    "needs a live check of omnigent claude with a subscription provider"
)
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
    MarkerEntry(
        f"{_CN}test_claude_native_daemon.py::"
        "test_launch_or_reuse_daemon_runner_reuses_online_runner",
        "posix_only",
        "OMNIGENT_SESSION_ENV_PASSTHROUGH is refused on Windows, where the hand-over file "
        "cannot be restricted to the account",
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
    # test_claude_native.py: terminals, pty and the POSIX env wrapper.
    *(
        MarkerEntry(f"{_CN_MAIN}{name}", "posix_only", _CN_PTY)
        for name in (
            "test_attach_reconnects_through_real_websocket_bounce",
            "test_attach_exits_on_real_websocket_close_with_4404",
            "test_read_fd_removes_reader_when_cancelled",
            "test_read_fd_removes_reader_after_reading",
            "test_attach_local_terminal_closes_ws_when_terminal_probe_reports_gone",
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
                "test_can_attach_direct_tmux_false_when_tmux_missing",
                "psmux is found outside PATH on Windows",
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
                "test_resolve_native_claude_config_subscription_uses_cli_login",
                _CN_ENV_WRAPPER,
            ),
            (
                "test_catalog_fingerprint_changes_when_the_cli_is_upgraded[True]",
                "resolves the wrapped launch through the POSIX env command",
            ),
            (
                "test_can_attach_direct_tmux_true_when_socket_local_and_tmux_present",
                "puts a fake tmux script on PATH; Windows looks for psmux",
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


@pytest.hookimpl(wrapper=True)
def pytest_make_collect_report(collector: pytest.Collector) -> Generator[None, object, object]:
    """Import the listed modules with the ``geteuid`` shim in place, so they collect on Windows."""
    path = getattr(collector, "path", None)
    listed = False
    if sys.platform == "win32" and isinstance(collector, pytest.Module) and path is not None:
        try:
            relative = path.relative_to(collector.config.rootpath).as_posix()
        except ValueError:
            relative = ""
        listed = relative in _GETEUID_AT_IMPORT_MODULES
    if not listed:
        return (yield)
    with windows_geteuid_shim():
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
    MarkerEntry(
        "tests/harnesses/claude_native/test_claude_native_fallbacks.py::"
        "test_local_run_defaults_claude_command_when_missing",
        "posix_only",
        "fakes shutil.which for tmux only; on Windows the launch looks up psmux, which a CI "
        "runner does not have",
    ),
    *(
        MarkerEntry(f"{_CN_MAIN}{name}", "posix_only", _CN_ENV_WRAPPER_ARGS)
        for name in (
            "test_claude_terminal_request_injects_claude_config",
            "test_claude_terminal_request_without_helper_preserves_credentials",
            "test_claude_terminal_request_preserves_user_model_arg",
        )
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

# Upstream timing tests that fail about once in ten runs on Windows when process shutdown is
# slow. Non-strict xfail keeps a pass a pass and stops one slow run from failing the sweep.
if sys.platform == "win32":
    MARKER_ENTRIES = (
        *MARKER_ENTRIES,
        MarkerEntry(
            "tests/inner/test_codex_native_executor.py::"
            "test_shell_wait_timeout_and_cancellation_do_not_consume_followup",
            "xfail",
            "times out on a slow Windows shell shutdown about once in ten runs",
        ),
        MarkerEntry(
            "tests/inner/test_pi_executor_windows.py::"
            "test_gateway_bridge_authenticates_and_cancels_helper_on_shutdown",
            "xfail",
            "helper cancellation races a slow Windows process shutdown in some runs",
        ),
    )


# Upstream test helpers the fork replaces while the upstream tests that call them run on
# Windows, keyed by test file: (module holding the replacements, helper names).
_UPSTREAM_HELPER_REPLACEMENTS: dict[str, tuple[str, tuple[str, ...]]] = {
    "tests/harnesses/claude_native/test_claude_native_bridge.py": (
        "tests.harnesses.claude_native.test_claude_native_bridge_windows",
        ("_picker_bridge_dir", "_redirect_home"),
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
    # test_cursor_native_bridge.py: Windows variants in test_cursor_native_bridge_windows.py
    *(
        MarkerEntry(
            f"tests/test_cursor_native_bridge.py::TestHooksConfig::{name}",
            "posix_only",
            "Windows hook commands use forward-slash paths and native shell quoting; "
            "the variant lives in tests/test_cursor_native_bridge_windows.py",
        )
        for name in (
            "test_build_hooks_config_quotes_spaced_paths",
            "test_write_hooks_config_replaces_stale_usage_hook",
            "test_write_hooks_config_writes_project_scoped_file",
        )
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


# test_pi_executor.py: the Windows variants live in test_pi_executor_windows.py
_PI_UPSTREAM = "tests/inner/test_pi_executor.py::"
_PI_WINDOWS_VARIANT = (
    "runs a POSIX shell helper or symlink; the Windows variant lives in "
    "tests/inner/test_pi_executor_windows.py"
)
MARKER_ENTRIES = (
    *MARKER_ENTRIES,
    *(
        MarkerEntry(f"{_PI_UPSTREAM}{name}", "posix_only", _PI_WINDOWS_VARIANT)
        for name in (
            "test_gateway_bridge_authenticates_and_cancels_helper_on_shutdown",
            "test_gateway_close_reaps_a_refresh_no_request_awaits",
            "test_gateway_helper_failure_is_bounded_and_redacted"
            "[printf secret; printf secret >&2; exit 1-command failed]",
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
    ("tests/runtime/harnesses/test_executor_adapter.py", "short_tmp_parent"): (
        _short_tmp_parent_in_system_tempdir
    ),
}


@pytest.hookimpl(wrapper=True)
def pytest_fixture_setup(
    fixturedef: pytest.FixtureDef[object], request: pytest.FixtureRequest
) -> Generator[None, object, object]:
    """Run the fork's Windows version of the upstream fixtures listed above."""
    if sys.platform == "win32":
        replacement = _UPSTREAM_FIXTURE_REPLACEMENTS.get((fixturedef.baseid, fixturedef.argname))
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
_SWEEP_CONSOLE_ATTACH = (
    "Windows refuses `omni claude` and `omni codex` console attach (windows_cli_common)"
)
_SWEEP_KIRO_GATED = (
    "native Kiro stays gated off on Windows until its load-buffer paste is verified "
    "against psmux (windows_harness_gate)"
)
_SWEEP_POSIX_UNINSTALLER = (
    "runs scripts/uninstall_oss.sh; Windows uninstalls with scripts/uninstall_windows_bundle.ps1"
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
        MarkerEntry(target, "posix_only", _SWEEP_CONSOLE_ATTACH)
        for target in (
            "tests/test_harness_startup_config.py::test_native_cli_persists_raw_args_not_config_merged",
            "tests/test_startup_events.py::test_native_callback_tracks_backend_failure_before_launch",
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
