"""Print the test files CI runs for the fork, one per line, for ``pytest @<file>``.

These are the test files that the upstream commit this checkout builds on does not have, so a
new fork test needs no list entry (``git add`` it first), and the upstream files named below.
Needs the full git history: check out with ``fetch-depth: 0``.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
PROFILES = Path(__file__).with_name("release-profiles.json")

# Upstream tests of code the fork patches; upstream does not run them on Windows.
UPSTREAM_TESTS = (
    "tests/git_providers/test_code_host_instances.py",
    "tests/git_providers/test_github_descriptor.py",
    "tests/git_providers/test_stdlib_imports.py",
    "tests/harnesses/claude_native/test_claude_native_billing_notice.py",
    "tests/harnesses/claude_native/test_claude_native_copy_mode.py",
    "tests/harnesses/claude_native/test_claude_native_daemon.py",
    "tests/harnesses/claude_native/test_claude_native_delivery_logging.py",
    "tests/harnesses/claude_native/test_claude_native_exit_on_escape_dialogs.py",
    "tests/harnesses/claude_native/test_claude_native_model_catalog.py",
    "tests/harnesses/claude_native/test_claude_native_overdrawn_prompt.py",
    "tests/harnesses/claude_native/test_claude_native_prompt_refusal_typed.py",
    "tests/harnesses/claude_native/test_claude_native_readiness_exit.py",
    "tests/harnesses/claude_native/test_claude_native_router_hook_settings.py",
    "tests/harnesses/claude_native/test_claude_native_shell_mode_draft.py",
    "tests/harnesses/claude_native/test_claude_native_status.py",
    "tests/harnesses/claude_native/test_input_guard_diagnostics.py",
    "tests/harnesses/pi_native/test_pi_native_bridge.py",
    "tests/harnesses/pi_native/test_pi_native_credentials.py",
    "tests/harnesses/pi_native/test_pi_native_extension.py",
    "tests/harnesses/pi_native/test_pi_native_resume.py",
    "tests/host/test_daemon_lifecycle.py",
    "tests/host/test_disk_status.py",
    "tests/repl/test_tmux_pane.py",
    "tests/runner/test_environment_filesystem.py",
    "tests/runner/test_routing.py",
    "tests/runner/test_runner_entry.py",
    "tests/server/routes/test_session_status_reconnect.py",
    "tests/server/scheduled/test_run_sharing.py",
    "tests/server/test_peer_send_recovery.py",
    "tests/server/test_runner_transport.py",
    "tests/spec/test_parser.py",
    "tests/spec/test_validator.py",
    "tests/terminals/test_registry.py",
    "tests/test_native_cost_popup.py",
    "tests/test_native_resume_hint.py",
    "tests/tools/builtins/test_load_skill.py",
)
NOT_RUN = {
    # Run by the E2E Tests workflow, which has their servers.
    "tests/e2e/test_claude_native_host_process_limit_e2e.py",
    "tests/e2e/test_claude_sdk_cold_start_image_replay_e2e.py",
    "tests/e2e/test_copilot_compatible_provider_e2e.py",
    "tests/e2e/test_repl_resume_markup_args_e2e.py",
    # Writes browser evidence; run by hand.
    "tests/e2e_ui/windows/test_psmux_terminal_evidence.py",
}


def _git(root: Path, *args: str) -> str:
    return subprocess.check_output(["git", *args], cwd=root, text=True)


def _contains(root: Path, sha: str) -> bool:
    command = ["git", "merge-base", "--is-ancestor", sha, "HEAD"]
    return subprocess.run(command, cwd=root, capture_output=True, check=False).returncode == 0


def fork_test_files(root: Path, targets: list[str]) -> list[str]:
    """The test files missing in the newest of the upstream ``targets`` the checkout contains."""
    contained = [sha for sha in targets if _contains(root, sha)]
    if not contained:
        raise SystemExit("The checkout has no upstream commit from release-profiles.json.")
    # By commit time: a release and a rolling target need not contain each other.
    base = max(contained, key=lambda sha: int(_git(root, "log", "-1", "--format=%ct", sha)))
    added = ("diff", "--name-only", "--no-renames", "--diff-filter=A", base)
    files = _git(root, *added, "--", ":(glob)tests/**/test_*.py").splitlines()
    return [path for path in files if path not in NOT_RUN]


if __name__ == "__main__":
    profiles = json.loads(PROFILES.read_text(encoding="utf-8"))["profiles"]
    listed = fork_test_files(ROOT, [profile["targetStableSHA"] for profile in profiles])
    print(*listed, *UPSTREAM_TESTS, sep="\n")
