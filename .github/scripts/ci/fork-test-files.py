"""Print the test files CI runs for the fork, one per line, for ``pytest @<file>``.

``--shard 2/4`` prints the second of four parts. With folders, it prints the arguments that run
that part of those folders instead of the fork's list.

These are the test files that the upstream commit this checkout builds on does not have, so a
new fork test needs no list entry (``git add`` it first), and the upstream files and folders
named below.
Needs the full git history: check out with ``fetch-depth: 0``.
"""

from __future__ import annotations

import argparse
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
# v0.27.0, the upstream release the fork builds on. Moves at each upstream integration.
UPSTREAM_RELEASE = "243ad3ceda26e43f6de6c960dba7e2333c029199"

# Upstream tests of code the fork patches; upstream does not run them on Windows.
UPSTREAM_TESTS = (
    "tests/dev/lint/test_lint_session_list_visibility.py",
    "tests/git_providers/test_code_host_instances.py",
    "tests/git_providers/test_github_descriptor.py",
    "tests/git_providers/test_stdlib_imports.py",
    "tests/harnesses/claude_native/test_claude_native.py",
    "tests/harnesses/claude_native/test_claude_native_billing_notice.py",
    "tests/harnesses/claude_native/test_claude_native_bridge.py",
    "tests/harnesses/claude_native/test_claude_native_copy_mode.py",
    "tests/harnesses/claude_native/test_claude_native_daemon.py",
    "tests/harnesses/claude_native/test_claude_native_delivery_logging.py",
    "tests/harnesses/claude_native/test_claude_native_dialog_below_composer.py",
    "tests/harnesses/claude_native/test_claude_native_exit_on_escape_dialogs.py",
    "tests/harnesses/claude_native/test_claude_native_model_catalog.py",
    "tests/harnesses/claude_native/test_claude_native_overdrawn_prompt.py",
    "tests/harnesses/claude_native/test_claude_native_prompt_refusal_typed.py",
    "tests/harnesses/claude_native/test_claude_native_program_status.py",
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
    "tests/native/test_native_resume_backup.py",
    "tests/onboarding/test_harness_readiness.py",
    "tests/onboarding/test_native_harnesses_windows_unavailable.py",
    "tests/repl/test_tmux_pane.py",
    "tests/runner/test_environment_filesystem.py",
    "tests/runner/test_routing.py",
    "tests/runner/test_runner_entry.py",
    "tests/runner/test_subagent_refusal_reuse.py",
    "tests/runner/transports/ws_tunnel/test_transport.py",
    "tests/server/routes/test_session_status_reconnect.py",
    "tests/server/routes/test_subagent_archived_child_idempotency.py",
    "tests/server/routes/test_workspace_inherited_host_authorization.py",
    "tests/server/scheduled/test_run_sharing.py",
    "tests/server/test_peer_send_recovery.py",
    "tests/server/test_runner_transport.py",
    "tests/runtime/test_process_manager.py",
    "tests/spec/test_parser.py",
    "tests/spec/test_validator.py",
    "tests/terminals/test_launch_failure_cleanup.py",
    "tests/terminals/test_registry.py",
    "tests/test_native_cost_popup.py",
    "tests/test_native_resume_hint.py",
    "tests/tools/builtins/test_load_skill.py",
)
# Every test file of these upstream folders.
UPSTREAM_FOLDERS = ("tests/harnesses/claude_native/forwarder",)
NOT_RUN = {
    # Run by the E2E Tests workflow, which has their servers.
    "tests/e2e/test_claude_native_host_process_limit_e2e.py",
    "tests/e2e/test_claude_sdk_cold_start_image_replay_e2e.py",
    "tests/e2e/test_copilot_compatible_provider_e2e.py",
    "tests/e2e/test_repl_resume_markup_args_e2e.py",
}
# Browser tests, run by the E2E UI workflow or by hand; the jobs of this list have no browser.
BROWSER_TESTS = "tests/e2e_ui/"


def _git(root: Path, *args: str) -> str:
    return subprocess.check_output(["git", *args], cwd=root, text=True)


def fork_test_files(root: Path, base: str) -> list[str]:
    """The test files the upstream commit ``base`` does not have."""
    added = ("diff", "--name-only", "--no-renames", "--diff-filter=A", base)
    files = _git(root, *added, "--", ":(glob)tests/**/test_*.py").splitlines()
    return [path for path in files if path not in NOT_RUN and not path.startswith(BROWSER_TESTS)]


def folder_files(root: Path, folders: list[str]) -> list[str]:
    """Every tracked test file under ``folders``."""
    patterns = [f":(glob){folder}/**/test_*.py" for folder in folders]
    return _git(root, "ls-files", "--", *patterns).splitlines()


def listed_files(root: Path, base: str) -> list[str]:
    """The files of the fork's list: its own tests and the named upstream ones."""
    upstream = [*UPSTREAM_TESTS, *folder_files(root, list(UPSTREAM_FOLDERS))]
    return [*fork_test_files(root, base), *upstream]


def shard_files(files: list[str], shard: int, shards: int) -> list[str]:
    """Part ``shard`` (from 1) of ``shards``; every file is in exactly one part."""
    if not 1 <= shard <= shards <= len(files):
        raise ValueError(f"no part {shard} of {shards} in {len(files)} test files")
    return files[shard - 1 :: shards]


def folder_shard_arguments(root: Path, folders: list[str], shard: int, shards: int) -> list[str]:
    """Pytest arguments that run one part of ``folders``.

    The folders stay the target, with the other parts ignored: pytest skips the files that cannot
    import on Windows only when it finds them itself, not when they are named.
    """
    files = folder_files(root, folders)
    own = set(shard_files(files, shard, shards))
    return [*folders, *(f"--ignore={path}" for path in files if path not in own)]


def main() -> None:
    parser = argparse.ArgumentParser(description="Print the test files CI runs for the fork.")
    parser.add_argument("--shard", default="1/1", help="part to print, as N/TOTAL")
    parser.add_argument(
        "folders", nargs="*", help="split these folders instead of the fork's list"
    )
    arguments = parser.parse_args()
    shard, shards = (int(number) for number in arguments.shard.split("/"))
    if arguments.folders:
        lines = folder_shard_arguments(ROOT, arguments.folders, shard, shards)
    else:
        lines = shard_files(listed_files(ROOT, UPSTREAM_RELEASE), shard, shards)
    print(*lines, sep="\n")


if __name__ == "__main__":
    main()
