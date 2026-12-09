<#
Run the current native-Windows-safe pytest checks.

This script intentionally separates collection from execution. Collection should
stay broad (`-m "not posix_only"`) so new import-time Windows regressions are
caught early. Execution stays on the stable subset until the broader sweep is
made deterministic.
#>

[CmdletBinding()]
param(
    [switch]$CollectOnly,
    [switch]$StableOnly
)

$ErrorActionPreference = 'Stop'

function Invoke-Step {
    param(
        [Parameter(Mandatory = $true)]
        [string]$Name,
        [Parameter(Mandatory = $true)]
        [string[]]$Command
    )

    Write-Host "`n==> $Name" -ForegroundColor Cyan
    Write-Host ("> " + ($Command -join ' ')) -ForegroundColor DarkGray
    & $Command[0] @($Command[1..($Command.Length - 1)])
    if ($LASTEXITCODE -ne 0) {
        throw "Step failed with exit code ${LASTEXITCODE}: $Name"
    }
}

Invoke-Step "import smoke" @('uv', 'run', 'python', '-c', "import omnigent; print('import omnigent OK')")
Invoke-Step "CLI smoke" @('uv', 'run', 'omnigent', '--help')

if (-not $StableOnly) {
    Invoke-Step "broad Windows-safe collection" @('uv', 'run', 'pytest', '-m', 'not posix_only', '--collect-only', '-q')
}

if ($CollectOnly) {
    Write-Host "`nCollection-only mode complete." -ForegroundColor Green
    exit 0
}

Invoke-Step "stable Windows unit subset" @(
    'uv', 'run', 'pytest',
    'tests/inner/test_proc_and_platform.py',
    'tests/runtime/harnesses/test_process_manager.py',
    'tests/runner/test_routing.py',
    'tests/runner/test_routing_fork.py',
    'tests/runner/transports/ws_tunnel/test_transport_fork.py',
    'tests/server/test_runner_transport.py',
    'tests/inner/test_sandbox_capabilities.py',
    'tests/test_windows_reparse_fork.py',
    'tests/test_project_connections.py',
    'tests/test_project_connection_models.py',
    'tests/test_fork_project_connection_create.py',
    'tests/test_fork_project_connection_launch.py',
    'tests/test_fork_project_connection_runner.py',
    'tests/test_project_binding.py',
    'tests/test_project_config_isolation.py',
    'tests/runtime/policies/test_fork_policy_project_context.py',
    'tests/test_cli_project_connection.py',
    'tests/server/routes/test_project_connections_api.py',
    'tests/server/test_local_cipher.py',
    'tests/server/test_local_cipher_windows_fork.py',
    'tests/test_managed_connections.py',
    'tests/server/routes/test_managed_connections_api.py',
    'tests/test_gateway_models.py',
    'tests/test_gateway_discovery.py',
    'tests/test_managed_connection_auto_models.py',
    'tests/server/routes/test_managed_connection_discovery_api.py',
    'tests/runner/test_managed_connection_delivery.py',
    'tests/server/test_managed_connection_broker.py',
    'tests/runner/test_managed_connection_gateway.py',
    'tests/server/test_connections_scope.py',
    'tests/server/test_fork_server_shutdown_listener.py',
    'tests/server/routes/test_project_connections_gates.py',
    'tests/server/routes/test_fork_project_connection_routes.py',
    'tests/server/routes/test_fork_connection_session_sweep.py',
    'tests/test_project_connections_copilot.py',
    'tests/server/routes/test_project_connections_copilot_api.py',
    'tests/inner/test_copilot_provider.py',
    'tests/runner/test_copilot_connection_delivery.py',
    'tests/inner/test_secret_env_fork.py',
    'tests/runtime/test_strict_secrets_fork.py',
    'tests/git_providers/test_azure_devops_server_flag.py',
    'tests/git_providers/test_azure_devops_server_config.py',
    'tests/inner/test_windows_jobobject_fail_closed_fork.py',
    'tests/inner/test_windows_private_path_fork.py',
    'tests/inner/test_pi_plugin_commands_windows.py',
    'tests/spec/test_parser_windows.py',
    'tests/spec/test_validator_windows.py',
    'tests/scripts/test_install_oss_ps1.py',
    'tests/scripts/test_install_windows_bundle_ps1.py',
    'tests/host/test_host_listing.py',
    'tests/host/test_windows_gone_session_runners.py',
    'tests/host/test_windows_runner_pool.py',
    'tests/onboarding/test_fork_harness_cli.py',
    'tests/harnesses/claude_native/test_claude_native_windows_hook_rewrite.py',
    'tests/harnesses/claude_native/test_policy_hook_timeout.py',
    'tests/host/test_windows_stale_temp_dirs.py',
    'tests/runner/test_native_psmux_gates.py',
    'tests/policies/test_windows_shell_policies.py',
    'tests/policies/test_blast_radius_indirect_deletes.py',
    'tests/policies/test_windows_shell_posix_parity.py',
    'tests/policies/test_windows_shell_bypasses.py',
    'tests/policies/test_worktree_guard_native_writes.py',
    'tests/runtime/policies/test_ask_reason_repeats.py',
    'tests/inner/test_codex_sdk_policy_hook.py',
    'tests/inner/test_codex_sdk_question.py',
    'tests/inner/test_codex_sdk_async_question.py',
    'tests/inner/test_codex_sdk_thread_question_config.py',
    'tests/runner/test_turn_cancel_log.py',
    'tests/runtime/test_fork_changes_panel_paths.py',
    'tests/test_workspace_runner_required.py',
    'tests/runtime/test_fork_question_tool_instruction.py',
    'tests/server/test_fork_runner_wake.py',
    'tests/server/test_fork_info_admin_features.py',
    'tests/runner/test_fork_missing_agent_log.py',
    'tests/inner/test_acp_copilot_policy_hook.py',
    'tests/inner/test_acp_policy_server_setting.py',
    'tests/test_fork_server_runner_settings.py',
    'tests/test_process_logging_fork.py',
    'tests/inner/test_windows_os_shell.py',
    'tests/policies/test_windows_host_dialect.py',
    'tests/policies/builtins/test_shell_heredocs_fork.py',
    'tests/policies/builtins/test_safety_pii_fork.py',
    'tests/host/test_windows_worktree_create.py',
    'tests/test_fork_patch_listing.py',
    'tests/host/test_windows_disk_status.py',
    'tests/inner/test_copilot_executor_hook.py',
    'tests/harnesses/claude_native/test_bridge_patches_windows.py',
    'tests/harnesses/claude_native/test_routed_settings_fork.py',
    'tests/harnesses/claude_native/test_windows_diagnostics.py',
    'tests/harnesses/test_windows_atomic_writes.py',
    'tests/server/routes/test_browse_windows_paths_fork.py',
    'tests/stores/test_local_artifact_store_concurrency_fork.py',
    'tests/runner/test_transient_failure_logging_fork.py',
    'tests/runner/test_windows_agent_bundle_fork.py',
    'tests/server/routes/test_mcp_declined_retry_fork.py',
    'tests/harnesses/codex_native/test_hook_windows_dialect.py',
    'tests/inner/test_acp_executor_windows.py',
    'tests/server/routes/test_session_delete_stops_runner.py',
    'tests/tools/test_windows_shell_tool.py',
    'tests/host/test_windows_worktree_release.py',
    'tests/dev/test_prepare_checkout.py',
    'tests/inner/test_codex_windows.py',
    'tests/inner/test_codex_windows_mcp_login.py',
    'tests/test_windows_paths.py',
    'tests/test_windows_catalog_store.py',
    'tests/inner/test_windows_links.py',
    'tests/inner/test_claude_windows.py',
    'tests/test_native_mux.py',
    'tests/test_mux_program_fork.py',
    'tests/test_fork_direct_imports.py',
    'tests/test_fork_mux_proxies.py',
    'tests/inner/test_windows_shutdown.py',
    'tests/runner/test_python_probe.py',
    'tests/harnesses/claude_native/test_claude_native_windows_hooks.py',
    'tests/server/routes/test_question_resolve_validation.py',
    'tests/inner/test_copilot_user_input.py',
    'tests/inner/test_acp_question_tool.py',
    'tests/harnesses/claude_native/test_windows_hook_transport.py',
    'tests/test_native_shell.py',
    'tests/test_native_resume_hint.py',
    'tests/test_native_resume_hint_windows.py',
    'tests/cli/test_session_create_fork.py',
    'tests/onboarding/test_acp_auth_fork.py',
    'tests/cli/test_cli_auth_expiry_fork.py',
    'tests/cli/test_windows_msi_update.py',
    'tests/cli/test_windows_prerequisites.py',
    'tests/cli/test_features_cli.py',
    'tests/cli/test_features_running_host.py',
    'tests/deploy/test_docker_entrypoint_managed_connections_fork.py',
    'tests/cli/test_windows_token_lock_timeout_fork.py',
    'tests/harnesses/codex_native/test_codex_native_fork.py',
    'tests/server/integration/test_mock_anthropic_messages_fork.py',
    'tests/server/routes/test_terminal_attach_fork.py',
    'tests/test_model_catalog_store_fork.py',
    'tests/cli/test_configure_models_fork.py',
    'tests/inner/test_windows_sandbox_policy.py',
    'tests/cli/test_windows_auth_tokens.py',
    'tests/test_native_cost_popup.py',
    'tests/test_native_cost_popup_fork.py',
    'tests/test_claude_native_turn_end_fork.py',
    'tests/runner/test_claude_native_cold_start_idle_fork.py',
    'tests/harnesses/claude_native/test_claude_native_unverified_submit.py',
    'tests/server/routes/test_runner_boot_extension_fork.py',
    'tests/test_native_cost_popup_windows.py',
    'tests/scripts/test_junit_summary.py',
    'tests/test_fork_test_isolation.py',
    'tests/test_windows_test_triage_fork.py',
    'tests/server/scheduled/test_run_sharing.py',
    'tests/runner/test_runner_entry.py',
    'tests/git_providers/test_code_host_instances.py',
    'tests/git_providers/test_github_descriptor.py',
    'tests/git_providers/test_stdlib_imports.py',
    'tests/repl/test_tmux_pane.py',
    'tests/harnesses/pi_native/test_pi_native_credentials.py',
    'tests/harnesses/pi_native/test_pi_native_bridge.py',
    'tests/harnesses/pi_native/test_pi_native_extension.py',
    'tests/harnesses/pi_native/test_pi_native_resume.py',
    'tests/test_attachment_text_decoding.py',
    'tests/inner/test_windows_attachments_bytes.py',
    'tests/terminals/test_windows_psmux.py::test_psmux_backend_reexport_preserves_identity',
    'tests/cli/test_windows_encoding_cli.py',
    'tests/git_providers/test_azure_devops_server.py',
    'tests/harnesses/claude_native/test_claude_native_fallbacks.py',
    'tests/harnesses/claude_native/test_panel_diagnostics.py',
    'tests/harnesses/claude_native/test_windows_lifecycle.py',
    'tests/harnesses/codex_native/test_windows_process_cleanup.py',
    'tests/host/test_disk_status.py',
    'tests/host/test_runner_process_stop.py',
    'tests/host/test_windows_create_dir.py',
    'tests/host/test_windows_path_refresh.py',
    'tests/native/test_windows_bridge_cleanup.py',
    'tests/native/test_windows_local_attach_refusal.py',
    'tests/native/test_windows_owner_claim.py',
    'tests/native/test_windows_tool_observer.py',
    'tests/onboarding/test_native_psmux_readiness.py',
    'tests/runner/test_fork_primary_session_exit.py',
    'tests/runner/test_windows_entry.py',
    'tests/server/routes/test_session_status_reconnect.py',
    'tests/server/test_fork_acp_model_options.py',
    'tests/server/test_fork_archived_runner_stop.py',
    'tests/server/test_fork_picker_agents.py',
    'tests/server/test_peer_send_recovery.py',
    'tests/server/test_windows_runner_transport.py',
    'tests/stores/test_windows_workspace_sharers.py',
    'tests/terminals/test_backend_release_contract.py',
    'tests/terminals/test_windows_psmux_hardening.py',
    'tests/test_windows_exec.py',
    'tests/test_windows_path_fixes.py',
    'tests/test_windows_processes.py',
    'tests/test_windows_text.py',
    'tests/test_windows_update.py',
    'tests/test_windows_workspace_text.py',
    '-m', 'not posix_only',
    '-p', 'no:cacheprovider', '-q'
)

Write-Host "`nWindows-safe pytest subset complete." -ForegroundColor Green
