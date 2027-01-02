"""Upstream files reach fork modules only through the patch registry or a pinned seam.

A seam is a direct ``omnigent._fork`` import inside an upstream file, kept where a
patch would have to copy upstream code. Each one is listed here, so a new seam or
an upstream change that moves or drops one fails until it is reviewed. Direct
imports of fork modules outside ``_fork`` are isolation debt, pinned by count.
"""

from __future__ import annotations

import ast
from collections import Counter
from collections.abc import Callable
from pathlib import Path

import omnigent
from tests._helpers.fork_manifest import ROOT, imported_names, is_fork_module, owned_modules

_SOURCE_ROOT = Path(omnigent.__file__).resolve().parent
_REGISTRY = "omnigent._fork.patches"

# path -> fork modules it imports directly, with the number of import statements.
_SEAMS: dict[str, Counter[str]] = {
    # Fork-owned leaf; not an upstream file.
    "terminals/windows_registry.py": Counter({"omnigent._fork.repl_terminal_log": 1}),
    # Fork-owned file; the reviewer model stays out of the lists it offers.
    "managed_connections.py": Counter({"omnigent._fork.project_connection_reviewer": 1}),
    # Fork-owned leaf; agent ids follow the program each row starts.
    "onboarding/fork_acp_agents.py": Counter({"omnigent._fork.acp_identity": 1}),
    # Fork-owned report and update; they share the table of CLIs that Settings may update.
    "harness_versions.py": Counter({"omnigent._fork.harness_version_sources": 1}),
    "onboarding/harness_report.py": Counter({"omnigent._fork.harness_version_sources": 1}),
    "onboarding/harness_update.py": Counter({"omnigent._fork.harness_version_sources": 1}),
    "cli.py": Counter({"omnigent._fork.host_workspace_path": 1}),
    # Fork-owned leaf; a sign-in variable counts as the runner gets it.
    "onboarding/fork_copilot_install.py": Counter({"omnigent._fork.acp_launch_settings": 1}),
    # The REPL marks its requests so an unattended gate counts it as a person watching.
    "chat.py": Counter({"omnigent._fork.unattended": 1}),
    # Windows file reads, edits and listings open through one link-refusing opener.
    "inner/os_env.py": Counter({"omnigent._fork.confined_fs": 1}),
    "runner/environment_filesystem.py": Counter({"omnigent._fork.confined_fs": 1}),
    "workspace_file_search.py": Counter({"omnigent._fork.confined_fs": 1}),
    "workspace_fs.py": Counter({"omnigent._fork.confined_fs": 1}),
    # The fork's release flag definitions join upstream's registry.
    "server/feature_flags.py": Counter({"omnigent._fork.feature_definitions": 1}),
    # Copilot SDK sub-agent completion carries the child's usage (W-478). The handlers of one
    # event route start a chat's commands and mode change on GitHub Copilot, and its event loop
    # posts the mode that Copilot reports.
    "runner/app.py": Counter(
        {
            # Its parts are closures: the harness processes, the server client and the flag.
            "omnigent._fork.background_commands": 1,
            "omnigent._fork.copilot_commands": 1,
            "omnigent._fork.copilot_native_clear": 1,
            "omnigent._fork.copilot_running_mode": 1,
            "omnigent._fork.copilot_sdk": 1,
            # An agent's to-do list and title: only the stream loop sees the harness's frame.
            "omnigent._fork.copilot_session_report": 1,
            # The title request is a closure: only it has the runner's server client.
            "omnigent._fork.project_connection_title": 1,
            "omnigent._fork.repl_terminal_log": 1,
        }
    ),
    # A Claude sub-agent's effort and tokens go to its child session.
    "harnesses/claude_native/forwarder.py": Counter({"omnigent._fork.claude_children": 1}),
    # Fork-owned hook entry; it asks the runner that started Claude as the Codex hook does.
    "harnesses/claude_native/hook_facts.py": Counter({"omnigent._fork.codex_hook_facts": 1}),
    # The Claude terminal holds ``idle`` until the transcript shows the turn ended.
    "runner/resource_registry.py": Counter({"omnigent._fork.claude_native_turn_end": 2}),
    "server/routes/hosts.py": Counter({"omnigent._fork.host_routes": 1}),
    # The opt-in ``families`` query parameter of the host MCP inventory route.
    "server/routes/mcp_servers.py": Counter({"omnigent._fork.host_inventory": 1}),
    "host/connect.py": Counter({"omnigent._fork.host_frames": 1}),
    "host/frames.py": Counter({"omnigent._fork.host_frames": 1}),
    "server/routes/host_tunnel.py": Counter({"omnigent._fork.host_frames": 1}),
    "server/routes/projects.py": Counter({"omnigent._fork.project_connection_routes": 1}),
    # Kept connections and unfiled sessions belong to the project write's own transaction.
    "stores/project_store/sqlalchemy_store.py": Counter(
        {"omnigent._fork.project_connection_store": 1}
    ),
    # One plan per native launch supplies the project connection's model, key and env.
    "runner/native/orchestration.py": Counter({"omnigent._fork.project_connection_native": 1}),
    # A /compact that nothing can answer yet, and the SDK's to-do and title events.
    "inner/copilot_executor.py": Counter(
        {"omnigent._fork.copilot_commands": 1, "omnigent._fork.copilot_session_report": 1}
    ),
    # A fork-owned file: its posts wait out the server's limit with the runner's other ones.
    "harnesses/copilot_native/forwarder.py": Counter({"omnigent._fork.held_posts": 1}),
    # `omnigent copilot` goes on in the chat that follows the one it showed.
    "harnesses/copilot_native/main.py": Counter({"omnigent._fork.copilot_native_hook_watch": 1}),
    # The fork-owned executor preserves terminal refusal reasons and marks damaged pictures.
    "inner/copilot_native_executor.py": Counter(
        {"omnigent._fork.copilot_native_hook_watch": 1, "omnigent._fork.copilot_pictures": 1}
    ),
    # The Copilot CLI mode check shares the SDK's vocabulary and execution-mode setting.
    "inner/copilot_cli_modes.py": Counter(
        {
            "omnigent._fork.copilot_acp_plan": 1,
            "omnigent._fork.copilot_manual_tools": 1,
            "omnigent._fork.copilot_mode_report": 1,
            "omnigent._fork.copilot_modes": 1,
        }
    ),
    "server/routes/_sessions/helpers.py": Counter({"omnigent._fork.declined_elicitations": 1}),
    "server/routes/_sessions/orchestration.py": Counter(
        {"omnigent._fork.declined_elicitations": 1, "omnigent._fork.unattended": 1}
    ),
    # Only the bundle route has both the session and the new agent's parsed bundle.
    "server/routes/sessions/routes_agent.py": Counter(
        {"omnigent._fork.acp_child_sessions": 1, "omnigent._fork.project_connection_create": 1}
    ),
    "server/routes/sessions/routes_core.py": Counter(
        {
            "omnigent._fork.copilot_commands": 1,
            "omnigent._fork.project_connection_create": 1,
            "omnigent._fork.project_connection_fork": 1,
            "omnigent._fork.project_connection_move": 1,
            # The checks and the change of a request that these routes parse and answer.
            "omnigent._fork.copilot_running_mode": 1,
            "omnigent._fork.unattended": 1,
        }
    ),
    "server/routes/sessions/routes_elicitations.py": Counter(
        {"omnigent._fork.question_answers": 1}
    ),
    "server/routes/sessions/routes_events.py": Counter(
        {
            "omnigent._fork.copilot_commands": 1,
            "omnigent._fork.copilot_native_subagents": 1,
            "omnigent._fork.copilot_running_mode": 1,
            "omnigent._fork.session_delete_runner_stop": 1,
            "omnigent._fork.unattended": 1,
        }
    ),
    "server/routes/sessions/routes_resources.py": Counter(
        {"omnigent._fork.windows_browse_path": 1}
    ),
    # Central settings: each reads the server, host or runner value through one
    # ``state.central_value`` call, not a copied rule.
    "git_providers/azure_devops_server_config.py": Counter({"omnigent._fork.central_settings": 1}),
    "inner/acp_policy_server_setting.py": Counter({"omnigent._fork.central_settings": 1}),
    # The Copilot SDK 2 session, a fork-owned collaborator of the executor; not an upstream file.
    "inner/copilot_sdk_session.py": Counter(
        {
            "omnigent._fork.copilot_children": 1,
            "omnigent._fork.copilot_commands": 1,
            "omnigent._fork.copilot_import": 1,
            "omnigent._fork.copilot_live_messages": 1,
            "omnigent._fork.copilot_manual_tools": 1,
            "omnigent._fork.copilot_modes": 4,
            "omnigent._fork.copilot_restart": 1,
            "omnigent._fork.copilot_native_calls": 1,
            "omnigent._fork.copilot_own_memory": 1,
            "omnigent._fork.copilot_repository_mcp": 1,
            "omnigent._fork.copilot_routes": 2,
            "omnigent._fork.tool_history": 1,
        }
    ),
    # Tool calls in the replayed history: one call in the middle of ``run_turn``.
    "inner/acp_executor.py": Counter({"omnigent._fork.tool_history": 1}),
    # One seam for everything the fork adds to the app: state, routes and host events.
    "server/app.py": Counter({"omnigent._fork.server_app": 1}),
    "server/fork_acp_policy_host_gate.py": Counter({"omnigent._fork.central_settings": 1}),
}


# Upstream file -> its import statements of fork modules outside ``_fork``. A count may
# only go down.
_LEAF_LIMITS = {
    "cli.py": 2,
    "cli_config.py": 2,
    "git_providers/azure_devops.py": 1,
    "harnesses/claude_native/bridge.py": 2,
    "harnesses/claude_native/status.py": 1,
    "harnesses/codex_native/app_server.py": 2,
    "host/connect.py": 1,
    "host/local_server.py": 1,
    "inner/claude_sdk_executor.py": 2,
    "inner/codex_executor.py": 1,
    "inner/codex_native_executor.py": 1,
    "inner/copilot_executor.py": 3,
    "inner/openai_agents_sdk_executor.py": 1,
    # Upstream's own import of its windows_jobobject_sandbox.
    "inner/pi_executor.py": 1,
    "inner/sandbox.py": 1,
    "inner/terminal.py": 1,
    "native/native_bridge_common.py": 1,
    "native/native_cost_popup.py": 1,
    "native/native_policy_hook.py": 1,
    "onboarding/acp_auth.py": 1,
    "onboarding/harness_readiness.py": 2,
    "policies/builtins/_shell.py": 4,
    "repl/_repl.py": 1,
    "runner/app.py": 3,
    "runner/azure_devops_client.py": 1,
    "runner/native/orchestration.py": 2,
    "runtime/harnesses/_executor_adapter.py": 1,
    "runtime/harnesses/_runner.py": 1,
    "runtime/workflow.py": 1,
    "server/app.py": 1,
    "server/routes/_sessions/orchestration.py": 3,
    "server/routes/host_credentials.py": 1,
    "server/routes/hosts.py": 1,
    "server/routes/sessions/routes_hooks.py": 1,
    "session_create_cli.py": 1,
    "spec/skill_sources.py": 1,
    "stores/credential_store/secret_cipher.py": 1,
    "terminals/program_status.py": 2,
}


def _imports_of(tree: ast.AST, path: str, wanted: Callable[[str], bool]) -> Counter[str]:
    """Count, per *wanted* module, the import statements of *path* that bring it in."""
    found: Counter[str] = Counter()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import | ast.ImportFrom):
            bound = imported_names(node, path)
            found.update({next((n for n in names if wanted(n)), "") for names in bound} - {""})
    return found


def _fork_imports(tree: ast.AST, path: str = "omnigent/probe.py") -> Counter[str]:
    return _imports_of(
        tree, path, lambda name: name.startswith("omnigent._fork.") and name != _REGISTRY
    )


def _is_leaf(name: str) -> bool:
    """A fork module outside ``_fork``, such as a ``windows_*`` neighbour of its caller."""
    return name in owned_modules() and not name.startswith("omnigent._fork")


def test_direct_fork_imports_are_the_pinned_seams() -> None:
    fork_dir = _SOURCE_ROOT / "_fork"
    seams: dict[str, Counter[str]] = {}
    for path in sorted(_SOURCE_ROOT.rglob("*.py")):
        if fork_dir in path.parents:
            continue
        found = _fork_imports(
            ast.parse(path.read_text(encoding="utf-8")), path.relative_to(ROOT).as_posix()
        )
        if found:
            seams[path.relative_to(_SOURCE_ROOT).as_posix()] = found
    assert seams == _SEAMS, (
        "a direct omnigent._fork import changed; prefer a patch in omnigent/_fork, "
        "or review the seam and update _SEAMS"
    )


def test_upstream_files_import_no_more_fork_modules_than_pinned() -> None:
    found: dict[str, int] = {}
    for path in sorted(_SOURCE_ROOT.rglob("*.py")):
        relative = path.relative_to(ROOT).as_posix()
        if is_fork_module(
            relative.removesuffix(".py").replace("/", ".").removesuffix(".__init__")
        ):
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        if count := sum(_imports_of(tree, relative, _is_leaf).values()):
            found[path.relative_to(_SOURCE_ROOT).as_posix()] = count
    assert found == _LEAF_LIMITS, (
        "an upstream file changed its imports of fork modules; a count may only go down: "
        "register a patch instead of a new import, and lower the number when one goes"
    )


def test_leaf_imports_are_counted_by_statement() -> None:
    tree = ast.parse(
        "from omnigent.native.mux import mux_program, psmux_on_path\n"
        "from omnigent.native import shell\n"
        "from . import mux\n"
        "from omnigent._fork.repl_terminal_log import log_repl_create_failure\n"
        "import os\n"
    )
    assert _imports_of(tree, "omnigent/native/probe.py", _is_leaf) == Counter(
        {"omnigent.native.mux": 2, "omnigent.native.shell": 1}
    )


def test_registry_import_is_ignored() -> None:
    tree = ast.parse(
        "from omnigent._fork import patches\n"
        "from omnigent._fork.repl_terminal_log import log_repl_create_failure\n"
    )
    assert _fork_imports(tree) == Counter({"omnigent._fork.repl_terminal_log": 1})
