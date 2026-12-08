# Fork maintenance workflows

This fork keeps the native Windows changes while continuing to ingest stable releases from `omnigent-ai/omnigent`.

For release integration and historical-contract recovery, use the maintained
[`omnigent-release-integration` skill](../.claude/skills/omnigent-release-integration/SKILL.md).
The [v0.19 isolation plan, archived](../docs/windows/archive/ISOLATION-PLAN-0.19.md) prioritizes
contract tests/primitives and shared terminal preparation before further
extraction. It is a plan, not permission to refactor or publish.

## Manual sync

Run **Actions -> Sync upstream release -> Run workflow**.

- `upstream_ref=latest-release` syncs the latest stable upstream GitHub release.
- `upstream_ref=main` syncs current upstream `main`, including unreleased commits.
- A tag such as `v0.15.0`, another branch, or a commit SHA can also be supplied.
- `target_branch` defaults to this fork's `main`.

The workflow always uses a PR; it does not push an upstream merge directly into `main`.

## Current pointers (2026-12-04)

- Current integration record: [RELEASE-INTEGRATION-0.24.md](../docs/windows/RELEASE-INTEGRATION-0.24.md); the 0.23 record is history.
- Isolation rules and gates: [WINDOWS-ISOLATION-ROADMAP.md](../docs/windows/WINDOWS-ISOLATION-ROADMAP.md).
- Open work register: [OPEN-WORK.md](../docs/windows/OPEN-WORK.md).
- Dated round logs (2026-10 and 2026-11): [archive](../docs/windows/archive/FORK-MAINTENANCE-ROUNDS-2026.md).

## Release validation

GitHub Actions is enabled on the fork. Runs are dispatched manually (`gh workflow run <file> -R MusicPartner/omnigent --ref <integration branch>`), by the user or by an agent the user has authorized for the current task, and only the affected workflows. `fork-release-ci.yml` has no push trigger. It keeps `pull_request` and `workflow_dispatch`, and fork validation is run by manual dispatch. Upstream-owned workflow files on main are not edited: changes to main are out of scope for integration work, and every upstream sync would restore them. Main's workflow files carry no `schedule:` triggers (verified 2026-12-01; no scheduled run since 2026-10-20). A sync of main can start upstream push workflows: the 2026-10-30 and 2026-10-31 syncs did (CI, UI Preview and web Tests failed on 2026-10-30), and the 2026-12-01 sync started none.

`fork-release-ci.yml` has no `push` filter. Do not add a push trigger to it.

`Fork release validation` runs focused Linux checks and the required native Windows gate, then builds the Windows CLI bundle and desktop ZIP. `Docker build` is separate; dispatch it with `publish=false` unless image publication is explicitly authorized.

The three stages are:

1. **Focused Linux compatibility**: Ruff plus the Windows integration surfaces and focused tests.
2. **Native Windows compatibility**: import/CLI smoke, upstream's hard Windows pair, the Windows-safe test subset, psmux installation/lifecycle tests, and the fork's required blocking broader Windows unit sweep. Only the separate upstream Windows sweep is optional and nonblocking.
3. **Windows artifact build**: production web UI build, core + lockstep SDK distributions, Twine metadata checks, bundled web UI and `omni`/`omnigent` entry-point assertions, clean wheel install, artifact-installer/uninstaller round-trip, checksums, and artifact upload.

Uploaded bundles are named `omnigent-windows-<commit-sha>` and are retained for 30 days. See `docs/windows/QUICKSTART.md` for installation, upgrades, local connection, and smoke testing.

## Housekeeping

`Fork housekeeping` has no weekly schedule and does not run automatically on main. Its manual interface describes two historical responsibilities; neither is authorized by this integration task:

- Disable upstream-only automation that is not useful in this fork, such as publishing/release, benchmark, reviewer assignment, doc-sync, merge-monitoring, and mobile bundle workflows. Core CI, Lint, E2E, E2E UI, native Windows, security/Trivy, and the fork workflows remain enabled.
- Delete same-repository branches matching `maintenance/*` or `upstream-sync/*` only after their PR has been merged and no Actions run is still active. Completed runs for those transient branches are also removed after the configured short retention window.

Only branches matching those two prefixes are ever deleted; every other branch, including `main` and the `windows-parity/*` integration branches, is left untouched.

## Workflow ownership

The permanent fork-specific layer is intentionally small:

- `.github/workflows/upstream-sync.yml` — ingest upstream releases through a PR.
- `.github/workflows/fork-release-ci.yml` — focused Linux/Windows validation and the installable Windows artifact.
- `.github/workflows/fork-housekeeping.yml` — keep transient branches/runs and fork-irrelevant upstream automation under control.

Upstream's core test workflows stay available instead of being forked into custom copies. Integration logic is concentrated in these files; additive main guards in the other workflows preserve the fork's manual-only default-branch policy.

## Windows isolation topic map (v0.17)

Windows-specific mechanics live in leaf modules so shared modules keep only their `IS_WINDOWS` branch and a call to the helper. Code was extracted verbatim, so existing monkeypatch targets on the callers still work.

| Topic | Windows leaf module(s) | Caller seam (keeps the `IS_WINDOWS` branch) | Tests |
| --- | --- | --- | --- |
| psmux terminal backend | `omnigent/terminals/psmux.py` | `omnigent/terminals/backend.py` re-exports the psmux classes unconditionally | `tests/terminals/test_windows_psmux.py` |
| Web workspace breadcrumbs | `web/src/shell/hostPaths.ts`, `web/src/shell/workspaceBreadcrumbs.ts` | `web/src/shell/WorkspacePicker.tsx` re-exports them | `web/src/shell/workspaceBreadcrumbs.test.ts` (existing helper tests remain in `WorkspacePicker.test.tsx`) |
| Host listing | `omnigent/host/host_listing.py` | `omnigent/host/connect.py` (`_handle_list_dir`) | `tests/host/test_host_listing.py` |
| Runner python probe | `omnigent/runner/python_probe.py` | `omnigent/runner/environment_filesystem.py` (`_run_python_probe`) | `tests/runner/test_python_probe.py` |
| Command parsing | `omnigent/native/shell.py` (`split_command()`) | `omnigent/inner/acp_executor.py`, `omnigent/update_check.py`, `omnigent/native/_native_resume_hint.py` | `tests/test_native_shell.py` |
| Codex CLI | `omnigent/inner/codex_windows.py` | `omnigent/inner/codex_executor.py` (`_find_codex_cli`) | `tests/inner/test_codex_windows.py` |
| Claude CLI | `omnigent/inner/claude_windows.py` | `omnigent/terminals/psmux.py` (launch), `omnigent/inner/claude_sdk_executor.py` (`_find_system_claude`) | `tests/inner/test_claude_windows.py`, `tests/terminals/test_windows_psmux.py` |
| Native terminal control | `omnigent/native/mux.py` | Claude bridge, native attach/preflight, cost popups, WebSocket liveness select the platform mux | `tests/test_native_mux.py`, `tests/terminals/test_windows_psmux.py` |
| Claude hooks | `omnigent/harnesses/claude_native/windows_hooks.py` | `omnigent/harnesses/claude_native/bridge.py` (readiness/lifecycle policy stays here) | `tests/harnesses/claude_native/test_claude_native_windows_hooks.py` |
| Shutdown | `omnigent/inner/_windows_shutdown.py` | `omnigent/inner/_proc.py` (`terminate_tree`), `omnigent/runtime/harnesses/_runner.py` | `tests/inner/test_windows_shutdown.py` |
| Native env | `omnigent/terminals/psmux.py` (`psmux_launch_env_unset`) | none: the psmux launch wrapper pops an absent `CLAUDE_CONFIG_DIR` | `tests/terminals/test_windows_psmux.py` |
| psmux readiness gate | `omnigent/terminals/psmux.py` (`native_terminal_supported()`: not Windows, or `psmux` on `PATH`) | `omnigent/onboarding/harness_readiness.py` (native harness availability and cache key), `omnigent/runner/native/orchestration.py` (start-error refusal payload), `omnigent/cli_common.py` (`reject_native_on_windows` guard) | `tests/onboarding/test_native_psmux_readiness.py`, `tests/onboarding/test_native_harnesses_windows_unavailable.py`, `tests/runner/test_native_psmux_gates.py`, `tests/runner/test_native_terminal_start_error_payload.py` |

Left in place on purpose:

- The runner transport locator and sandbox-capability seams.
- General (non-Windows) fixes: catalogs, SSE readiness, worktree error handling, and shared UI fixes.
- Upstream path helpers other than the four moved to `hostPaths.ts` stay in `WorkspacePicker.tsx`.

Rules:

- New Windows mechanics go into a leaf module, not a shared module.
- Psmux tests that monkeypatch `IS_WINDOWS` or `shutil` must patch `omnigent.terminals.psmux`.
- `workspaceBreadcrumbs.ts` and `hostPaths.ts` must not import `WorkspacePicker.tsx` (oxlint `import/no-cycle`).
