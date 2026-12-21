"""Upstream files reach fork modules only through the patch registry or a pinned seam.

A seam is a direct ``omnigent._fork`` import inside an upstream file, kept where a
patch would have to copy upstream code. Each one is listed here, so a new seam or
an upstream change that moves or drops one fails until it is reviewed.
"""

from __future__ import annotations

import ast
from collections import Counter
from pathlib import Path

import omnigent

_SOURCE_ROOT = Path(omnigent.__file__).resolve().parent
_REGISTRY = "omnigent._fork.patches"

# path -> fork modules it imports directly, with the number of import statements.
_SEAMS: dict[str, Counter[str]] = {
    # Fork-owned leaf; not an upstream file.
    "terminals/windows_registry.py": Counter({"omnigent._fork.repl_terminal_log": 1}),
    "cli.py": Counter({"omnigent._fork.host_workspace_path": 1}),
    # The REPL marks its requests so an unattended gate counts it as a person watching.
    "chat.py": Counter({"omnigent._fork.unattended": 1}),
    # Windows file reads, edits and listings open through one link-refusing opener.
    "inner/os_env.py": Counter({"omnigent._fork.confined_fs": 1}),
    "runner/environment_filesystem.py": Counter({"omnigent._fork.confined_fs": 1}),
    "workspace_file_search.py": Counter({"omnigent._fork.confined_fs": 1}),
    "workspace_fs.py": Counter({"omnigent._fork.confined_fs": 1}),
    # The ACP agent parser and its save path share one default: Copilot CLI opens file mentions.
    "onboarding/acp_auth.py": Counter({"omnigent._fork.acp_copilot_file_mentions": 1}),
    # Copilot SDK sub-agent completion carries the child's usage (W-478).
    "runner/app.py": Counter(
        {
            "omnigent._fork.copilot_sdk": 1,
            "omnigent._fork.unattended": 2,
            "omnigent._fork.repl_terminal_log": 1,
            "omnigent._fork.turn_cancel_log": 1,
        }
    ),
    "runner/resource_registry.py": Counter({"omnigent._fork.claude_native_turn_end": 2}),
    "runtime/harnesses/_executor_adapter.py": Counter({"omnigent._fork.codex_sdk_question": 1}),
    "server/routes/hosts.py": Counter({"omnigent._fork.host_routes": 1}),
    # The opt-in ``families`` query parameter of the host MCP and plugin inventory routes.
    "server/routes/mcp_servers.py": Counter({"omnigent._fork.host_inventory": 1}),
    "server/routes/plugins.py": Counter({"omnigent._fork.host_inventory": 1}),
    "harness_install_spec.py": Counter({"omnigent._fork.harness_version_sources": 1}),
    "host/connect.py": Counter({"omnigent._fork.host_frames": 1}),
    "host/frames.py": Counter({"omnigent._fork.host_frames": 1}),
    "server/routes/host_tunnel.py": Counter({"omnigent._fork.host_frames": 1}),
    "server/routes/projects.py": Counter({"omnigent._fork.project_connection_routes": 1}),
    # One object per native launch supplies the project connection's model, key and env.
    "runner/native/orchestration.py": Counter({"omnigent._fork.project_connection_native": 2}),
    "inner/acp_models.py": Counter({"omnigent._fork.copilot_acp_effort": 1}),
    # The Copilot CLI mode check shares the SDK's vocabulary and execution-mode setting.
    "inner/acp_assisted.py": Counter({"omnigent._fork.copilot_modes": 1}),
    "server/routes/_sessions/helpers.py": Counter(
        {"omnigent._fork.copilot_acp_effort": 1, "omnigent._fork.declined_elicitations": 1}
    ),
    "server/routes/_sessions/orchestration.py": Counter(
        {"omnigent._fork.declined_elicitations": 1, "omnigent._fork.unattended": 1}
    ),
    "server/routes/sessions/routes_hooks.py": Counter({"omnigent._fork.unattended": 1}),
    "server/routes/sessions/routes_core.py": Counter(
        {
            "omnigent._fork.project_connection_create": 1,
            "omnigent._fork.project_connection_fork": 1,
            "omnigent._fork.project_connection_move": 2,
        }
    ),
    "server/routes/sessions/routes_elicitations.py": Counter(
        {"omnigent._fork.question_answers": 1}
    ),
    "server/routes/sessions/routes_events.py": Counter(
        {"omnigent._fork.session_delete_runner_stop": 1}
    ),
    "server/routes/sessions/routes_resources.py": Counter(
        {"omnigent._fork.windows_browse_path": 1}
    ),
    # Central settings: each reads the server, host or runner value through one
    # ``state.central_value`` or ``registry.effective_value`` call, not a copied rule.
    "git_providers/azure_devops_server_config.py": Counter({"omnigent._fork.central_settings": 1}),
    "inner/acp_policy_server_setting.py": Counter({"omnigent._fork.central_settings": 1}),
    "inner/request_secret_tool.py": Counter({"omnigent._fork.central_settings": 1}),
    # The Copilot SDK builds its CLI env and handles events inline in one method: one guarded
    # line adds the privacy switch, one routes sub-agent events (W-478), one applies and
    # verifies the session's permission and execution modes.
    "inner/copilot_executor.py": Counter(
        {
            "omnigent._fork.outbound_privacy": 1,
            "omnigent._fork.copilot_children": 1,
            "omnigent._fork.copilot_modes": 1,
        }
    ),
    "runtime/strict_secrets.py": Counter({"omnigent._fork.central_settings": 1}),
    # One seam for everything the fork adds to the app: state, routes and host events.
    "server/app.py": Counter({"omnigent._fork.server_app": 1}),
    "server/fork_acp_policy_host_gate.py": Counter({"omnigent._fork.central_settings": 1}),
}


def _fork_imports(tree: ast.AST) -> Counter[str]:
    found: Counter[str] = Counter()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            if node.module == "omnigent._fork":
                for alias in node.names:
                    found[f"omnigent._fork.{alias.name}"] += 1
            elif node.module.startswith("omnigent._fork."):
                found[node.module] += 1
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.startswith("omnigent._fork."):
                    found[alias.name] += 1
    found.pop(_REGISTRY, None)
    return found


def test_direct_fork_imports_are_the_pinned_seams() -> None:
    fork_dir = _SOURCE_ROOT / "_fork"
    seams: dict[str, Counter[str]] = {}
    for path in sorted(_SOURCE_ROOT.rglob("*.py")):
        if fork_dir in path.parents:
            continue
        found = _fork_imports(ast.parse(path.read_text(encoding="utf-8")))
        if found:
            seams[path.relative_to(_SOURCE_ROOT).as_posix()] = found
    assert seams == _SEAMS, (
        "a direct omnigent._fork import changed; prefer a patch in omnigent/_fork, "
        "or review the seam and update _SEAMS"
    )


def test_registry_import_is_ignored() -> None:
    tree = ast.parse(
        "from omnigent._fork import patches\n"
        "from omnigent._fork.turn_cancel_log import turn_cancel_log_level\n"
    )
    assert _fork_imports(tree) == Counter({"omnigent._fork.turn_cancel_log": 1})
