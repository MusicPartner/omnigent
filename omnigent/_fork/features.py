"""Declaration of the fork's features and the files each one owns (data only).

Each feature becomes one upstream pull request, or for ``connections`` one isolated
fork-only feature, and must be removable without editing the others.
``tests/test_fork_features.py`` guards the declaration. This module imports nothing from
the fork so a guard or a tool can read it without loading any topic module.

``infrastructure`` is the base every feature may import; edges to it need no ``depends``.
It imports no feature itself. Two features that change the same upstream name each register
their own patch layer, and a feature adds to a shared step by registering with it, so
``depends`` holds only what a feature builds on.
"""

from __future__ import annotations

from dataclasses import dataclass

# Every topic module of the patch registry with the feature that owns it, in the order
# they load, which is the order their patches apply.
_TOPIC_OWNERS = {
    "windows_shutdown": "windows",
    "windows_codex": "windows",
    "windows_cli_text": "windows",
    "windows_launch": "windows",
    "windows_terminals": "windows",
    "windows_prerequisites": "windows",
    "windows_claude_bridge": "windows",
    "claude_native_bridge_fixes": "upstream_fixes",
    "windows_os_env": "windows",
    "windows_host_cli": "windows",
    "windows_host_service": "windows",
    "windows_runner": "windows",
    "copilot_login": "copilot",
    "windows_misc": "windows",
    "windows_text_encoding": "windows",
    "windows_links": "windows",
    "windows_policies": "windows",
    "push_target": "policy_rules",
    "windows_path_fixes": "windows",
    "windows_locks_and_secrets": "windows",
    "windows_daemon_locks": "windows",
    "windows_processes": "windows",
    "picker_agents": "host_discovery",
    "windows_server_sessions": "windows",
    "server_sessions": "upstream_fixes",
    "codex_sdk_policy": "policy_parity",
    "acp_copilot_policy": "policy_parity",
    "copilot_cli": "copilot",
    "copilot_acp_effort": "copilot",
    "copilot_sdk": "copilot",
    "unattended": "unattended",
    "windows_atomic_writes": "windows",
    "windows_attachments": "windows",
    "codex_sdk_question": "policy_parity",
    "acp_question": "policy_parity",
    "tool_events": "policy_parity",
    "windows_claude_diagnostics": "windows",
    "windows_pi_plugin_commands": "windows",
    "windows_pi_skill_sources": "windows",
    "windows_harness_cli": "windows",
    "copilot_harness_install": "copilot",
    "acp_copilot_file_mentions": "copilot",
    "features_command": "infrastructure",
    "azure_devops_settings": "azure_devops",
    "server_runner_settings": "central_settings",
    "central_settings.host": "central_settings",
    "signin_expiry": "secrets",
    "project_connections_topic": "connections",
    "rotation": "connections",
    "harness_connections": "connections",
    "launch_stages": "infrastructure",
    "copilot_native_launch": "infrastructure",
    "process_logging_quiet_http": "upstream_fixes",
    "mux_proxies": "windows",
    "credentials_fail_closed": "secrets",
    "outbound_privacy": "outbound_privacy",
    "claude_usage": "claude_usage",
    "pii_categories": "policy_rules",
    "windows_copilot_gateway": "windows",
    "acp_launch_settings": "host_discovery",
    "harness_startup_copilot": "copilot",
    "host_frames": "harness_versions",
    "copilot_inventory": "copilot",
    "copilot_account_probe": "copilot",
    "request_secret": "secrets",
    "azure_devops_server": "azure_devops",
    "azure_devops_mcp": "azure_devops",
    "azure_devops_cli_login": "azure_devops",
    "loop_guard_polling": "policy_rules",
    "policy_project": "policy_rules",
    "claude_resume_transcript": "upstream_fixes",
    "claude_children": "upstream_fixes",
}
TOPICS = {f"omnigent._fork.{name}": owner for name, owner in _TOPIC_OWNERS.items()}


@dataclass(frozen=True)
class ForkFeature:
    """One fork feature.

    ``flags`` are release flags from ``omnigent/server/feature_flags.py``. ``paths`` are
    repo-relative globs of the files the feature owns; a file named in full belongs to that
    feature, whatever globs match it. ``depends`` lists the features it may import from.
    """

    id: str
    title: str
    upstream_pr: bool
    flags: tuple[str, ...] = ()
    paths: tuple[str, ...] = ()
    depends: tuple[str, ...] = ()

    @property
    def topics(self) -> tuple[str, ...]:
        """The feature's entries of :data:`TOPICS`."""
        return tuple(topic for topic, owner in TOPICS.items() if owner == self.id)


FEATURES: tuple[ForkFeature, ...] = (
    ForkFeature(
        id="windows",
        title="Native Windows support",
        upstream_pr=True,
        flags=("runner_pool",),
        paths=(
            "omnigent/**/windows_*.py",
            "omnigent/_fork/confined_fs.py",
            "omnigent/_fork/host_workspace_path.py",
            "omnigent/_fork/mux_proxies.py",
            "omnigent/_fork/repl_terminal_log.py",
            "omnigent/host/host_listing.py",
            "omnigent/host/runner_process_stop.py",
            "omnigent/harnesses/claude_native/memory_permission_hook.py",
            "omnigent/harnesses/codex_native/hook_windows.py",
            "omnigent/inner/_windows_shutdown.py",
            "omnigent/inner/claude_windows.py",
            "omnigent/inner/codex_windows.py",
            "omnigent/inner/codex_windows_mcp_login.py",
            "omnigent/inner/copilot_gateway_windows.py",
            "omnigent/inner/pi_windows.py",
            "omnigent/inner/pi_windows_auth.py",
            "omnigent/inner/sandbox_capabilities.py",
            "omnigent/native/mux.py",
            "omnigent/onboarding/fork_harness_cli.py",
            "omnigent/runner/python_probe.py",
            "omnigent/terminals/backend.py",
            "omnigent/terminals/psmux.py",
            "omnigent/workspace_runner_required.py",
            "web/src/lib/forkTerminalPathWord*",
            "web/src/lib/windowsPathLinks*",
            "web/src/shell/hostPaths*",
        ),
        depends=("policy_parity", "policy_rules"),
    ),
    ForkFeature(
        id="copilot",
        title="GitHub Copilot harness",
        upstream_pr=True,
        paths=(
            "omnigent/_fork/acp_copilot_file_mentions.py",
            "omnigent/_fork/copilot_*.py",
            "omnigent/_fork/harness_startup_copilot.py",
            "omnigent/inner/copilot_cli_modes.py",
            "omnigent/inner/copilot_models.py",
            "omnigent/inner/copilot_sdk_session.py",
            "omnigent/onboarding/copilot_cli_login.py",
            "omnigent/onboarding/copilot_sdk_distribution.py",
            "omnigent/onboarding/copilot_sign_in.py",
            "omnigent/onboarding/fork_copilot_install.py",
            "omnigent/runner/copilot_github_token.py",
            "web/src/hooks/forkHarnessInventory.ts",
            "web/src/lib/forkCopilotAccount*",
            "web/src/pages/settings/ForkHarnessAccountDetails.test.tsx",
            "web/src/pages/settings/SettingsHarnessesCopilotPages.test.tsx",
            "web/src/shell/CopilotPermissionPickers.tsx",
            "web/src/shell/useCopilotPermission*",
        ),
        depends=("policy_parity", "host_discovery", "windows"),
    ),
    ForkFeature(
        id="policy_parity",
        title="Policy and question support across harnesses",
        upstream_pr=True,
        flags=("acp_policy_all_tools",),
        paths=(
            "omnigent/_fork/acp_copilot_policy.py",
            "omnigent/_fork/acp_question.py",
            "omnigent/_fork/codex_sdk_policy.py",
            "omnigent/_fork/codex_sdk_question.py",
            "omnigent/_fork/declined_elicitations.py",
            "omnigent/_fork/tool_events.py",
            "omnigent/harnesses/codex_native/async_question.py",
            "omnigent/inner/acp_assisted.py",
            "omnigent/inner/acp_assisted_hook.py",
            "omnigent/inner/acp_copilot_policy_hook.py",
            "omnigent/inner/acp_policy_feedback.py",
            "omnigent/inner/acp_policy_server_setting.py",
            "omnigent/inner/acp_question_tool.py",
            "omnigent/inner/codex_sdk_async_question.py",
            "omnigent/inner/codex_sdk_policy_hook.py",
            "omnigent/inner/codex_sdk_question.py",
            "omnigent/inner/copilot_tool_hook.py",
            "omnigent/inner/tool_event_wrappers.py",
            "omnigent/inner/tool_vocabularies.py",
            "omnigent/runtime/tool_events.py",
            "omnigent/server/fork_acp_policy_host_gate.py",
        ),
        depends=("central_settings",),
    ),
    ForkFeature(
        id="host_discovery",
        title="Host-discovered harnesses and models",
        upstream_pr=True,
        paths=(
            "omnigent/_fork/acp_launch_settings.py",
            "omnigent/_fork/host_inventory.py",
            "omnigent/_fork/picker_agents.py",
            "omnigent/inner/acp_models.py",
            "omnigent/server/fork_acp_model_options.py",
            "omnigent/server/fork_picker_agents.py",
            "web/src/lib/pickerHarnessModels*",
            "web/src/lib/pickerSdkHarnesses*",
        ),
    ),
    ForkFeature(
        id="azure_devops",
        title="Azure DevOps Server",
        upstream_pr=True,
        flags=("azure_devops_server",),
        paths=(
            "omnigent/_fork/azure_devops_*.py",
            "omnigent/git_providers/azure_devops_server.py",
            "omnigent/git_providers/azure_devops_server_config.py",
            "omnigent/policies/builtins/azure_devops.py",
            "omnigent/runner/azure_devops_cli_login.py",
            "omnigent/runner/azure_devops_server.py",
            "omnigent/runner/git_providers/azure_devops_mcp.py",
            "web/src/components/scheduled/azureDevOpsTrigger*",
        ),
        depends=("central_settings",),
    ),
    ForkFeature(
        id="central_settings",
        title="Central settings framework",
        upstream_pr=True,
        paths=(
            "omnigent/_fork/central_settings/*.py",
            "omnigent/_fork/server_runner_settings.py",
            "omnigent/stores/central_settings_store.py",
            "web/src/components/CentralSettingHosts*",
            "web/src/components/ForkCentralSettings*",
            "web/src/hooks/forkCentralSettings*",
            "web/src/lib/forkCentralSettings*",
        ),
    ),
    ForkFeature(
        id="outbound_privacy",
        title="Outbound privacy",
        upstream_pr=True,
        flags=("outbound_privacy",),
        paths=(
            "omnigent/_fork/outbound_privacy.py",
            "web/src/lib/outboundPrivacy*",
        ),
        depends=("central_settings",),
    ),
    ForkFeature(
        id="secrets",
        title="Secret handling",
        upstream_pr=True,
        flags=("request_secret", "credentials_fail_closed"),
        paths=(
            "omnigent/_fork/credentials_fail_closed.py",
            "omnigent/_fork/request_secret.py",
            "omnigent/_fork/signin_expiry.py",
            "omnigent/inner/request_secret_tool.py",
            "omnigent/runtime/strict_secrets.py",
            "omnigent/server/fork_request_secret.py",
            "web/src/components/blocks/ElicitationSchemaForm.secret.test.tsx",
            "web/src/lib/secretFields.ts",
        ),
        depends=("central_settings",),
    ),
    ForkFeature(
        id="harness_versions",
        title="Harness versions and updates",
        upstream_pr=True,
        paths=(
            "omnigent/_fork/harness_version_sources.py",
            "omnigent/_fork/host_frames.py",
            "omnigent/_fork/host_routes.py",
            "omnigent/harness_versions.py",
            "omnigent/onboarding/harness_report.py",
            "omnigent/onboarding/harness_update.py",
            "web/src/hooks/useHarnessReport*",
            "web/src/lib/forkHarnessRows*",
            "web/src/lib/harnessReport*",
            "web/src/lib/harnessRows*",
            "web/src/pages/settings/ForkHarnessDetails.tsx",
            "web/src/pages/settings/ForkHarnessReadyStatus.tsx",
            "web/src/pages/settings/ForkHarnessRows.tsx",
            "web/src/pages/settings/HarnessVersionInfo*",
            "web/src/pages/settings/search/catalog/forkHarnessPages.ts",
        ),
    ),
    ForkFeature(
        id="unattended",
        title="Unattended sessions",
        upstream_pr=True,
        flags=("unattended_sessions",),
        paths=("omnigent/_fork/unattended.py",),
        depends=("policy_parity", "copilot"),
    ),
    ForkFeature(
        id="connections",
        title="Managed LLM connections",
        upstream_pr=False,
        flags=("project_connections", "connection_attribution_headers"),
        paths=(
            "omnigent/_fork/harness_connections.py",
            "omnigent/_fork/project_connection*.py",
            "omnigent/_fork/rotation.py",
            "omnigent/gateway_discovery.py",
            "omnigent/inner/sdk_connection_handoff.py",
            "omnigent/managed_connection_store.py",
            "omnigent/managed_connections.py",
            "omnigent/project_binding.py",
            "omnigent/project_config_isolation.py",
            "omnigent/project_connection_models.py",
            "omnigent/project_connections.py",
            "omnigent/runner/harness_connection.py",
            "omnigent/runner/managed_connection_delivery.py",
            "omnigent/server/connection_session_sweep.py",
            "omnigent/server/managed_connection_broker.py",
            "omnigent/server/routes/managed_connections.py",
            "omnigent/server/token_scopes.py",
            "omnigent/stores/credential_store/local_cipher.py",
            "omnigent/stores/credential_store/windows_local_key.py",
            "web/src/components/connections/*",
            "web/src/hooks/useConnections.ts",
            "web/src/lib/connectionsApi*",
            "web/src/lib/connectionsForm*",
            "web/src/shell/ProjectSettingsDialog.connections.test.tsx",
            "web/src/shell/connectionsSettingsNav*",
        ),
    ),
    ForkFeature(
        id="claude_usage",
        title="Claude usage settings",
        upstream_pr=True,
        paths=("omnigent/_fork/claude_usage.py",),
        depends=("central_settings",),
    ),
    ForkFeature(
        id="policy_rules",
        title="Fixes to the built-in policies and the shell reading they share",
        upstream_pr=True,
        paths=(
            "omnigent/_fork/loop_guard_polling.py",
            "omnigent/_fork/pii_categories.py",
            "omnigent/_fork/policy_project.py",
            "omnigent/_fork/push_target.py",
            "omnigent/policies/session_workspace.py",
            "omnigent/policies/shell_heredoc.py",
        ),
    ),
    ForkFeature(
        id="upstream_fixes",
        title="Small platform-neutral fixes",
        upstream_pr=True,
        paths=(
            "omnigent/_fork/claude_children.py",
            "omnigent/_fork/claude_native_bridge_fixes.py",
            "omnigent/_fork/claude_native_turn_end.py",
            "omnigent/_fork/claude_resume_transcript.py",
            "omnigent/fork_session_denial.py",
            "omnigent/_fork/process_logging_quiet_http.py",
            "omnigent/_fork/question_answers.py",
            "omnigent/_fork/server_sessions.py",
            "omnigent/_fork/session_delete_runner_stop.py",
            "omnigent/_fork/turn_cancel_log.py",
            "omnigent/harnesses/claude_native/panel_diagnostics.py",
            "omnigent/harnesses/claude_native/unverified_submit.py",
            "omnigent/native/_native_resume_backup.py",
            "omnigent/runner/fork_*.py",
            "omnigent/server/fork_archived_runner_stop.py",
            "omnigent/server/fork_environment_instructions.py",
            "omnigent/server/routes/sessions/fork_routes_wake.py",
            "web/src/components/approvals/pendingApprovals.fork.test.tsx",
            "web/src/hooks/forkPendingElicitations*",
            "web/src/hooks/useWakeRunner*",
            "web/src/shell/RunnerWakeHint*",
            "web/src/store/forkSessionReady*",
        ),
    ),
    ForkFeature(
        id="infrastructure",
        title="Patch registry, guards, flag registry, CI and release tooling",
        upstream_pr=False,
        paths=(
            "omnigent/_fork/__init__.py",
            # Approvals, connections, policy and privacy each add to this one launch.
            "omnigent/_fork/copilot_native_launch.py",
            "omnigent/_fork/feature_definitions.py",
            "omnigent/_fork/features.py",
            "omnigent/_fork/features_command.py",
            "omnigent/_fork/launch_stages.py",
            "omnigent/_fork/patches.py",
            "omnigent/_fork/server_app.py",
            # Upstream's host routes reach it through ``host_routes``, so no feature owns it.
            "omnigent/_fork/signin_hygiene.py",
            "omnigent/features_cli.py",
            # Shared by features 2 and 11: the route contract, the model rules, and the
            # handoff codec that stays until the Copilot SDK 2 adapter replaces it.
            "omnigent/gateway_models.py",
            # The Copilot harness, the policy hook and outbound privacy act on this one agent.
            "omnigent/inner/copilot_cli_agent.py",
            "omnigent/inner/copilot_provider.py",
            "omnigent/model_routes.py",
            "omnigent/runtime/launch_contributions.py",
            # Platform leaves that import no feature: every feature quotes, locks, spawns and
            # writes private files through them, on Windows and elsewhere.
            "omnigent/inner/codex_windows_env.py",
            "omnigent/inner/secret_env.py",
            "omnigent/inner/windows_private_path.py",
            "omnigent/native/shell.py",
            "omnigent/native/windows_python.py",
            "omnigent/windows_exec.py",
            "omnigent/windows_file_locks.py",
            "omnigent/windows_paths.py",
            "omnigent/windows_utf8_mode.py",
            "dev/fork/*",
        ),
    ),
)

# Topics that serve more than one feature, with the other features they serve. Each is
# owned by its main feature above and is not split here.
MIXED_TOPICS: dict[str, tuple[str, ...]] = {
    "omnigent._fork.windows_os_env": ("upstream_fixes",),
    "omnigent._fork.windows_runner": ("upstream_fixes",),
    "omnigent._fork.windows_claude_bridge": ("upstream_fixes",),
    "omnigent._fork.windows_locks_and_secrets": ("secrets",),
    "omnigent._fork.picker_agents": ("copilot",),
    # Its ``run_turn`` wrapper also applies the policy hook's tamper check.
    "omnigent._fork.copilot_cli": ("policy_parity",),
    # It forwards the relay switch, and the question tool is served on that relay.
    "omnigent._fork.acp_launch_settings": ("policy_parity",),
    "omnigent._fork.process_logging_quiet_http": ("windows",),
}
