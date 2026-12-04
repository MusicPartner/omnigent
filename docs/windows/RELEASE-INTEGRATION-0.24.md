# Windows release integration record: upstream v0.24.0

Status: merge in progress on `windows-parity/v0.24-integration`. Version and lock resolution is done. Test conflicts, the registry fingerprint review and the CI release profile are in progress. Push and Actions dispatch are pending maintainer confirmation.

## Scope and refs

- Date, operator and request: 2026-12-02; coding agent; upstream stable release integration into the Windows fork.
- Fork source branch/full SHA: `windows-parity/v0.23-integration` at `5a14531b226016f0dcaaf5d07593b85a9d0481f0` (validated checkpoint `50a9a3f7b` plus docs).
- Previous upstream stable tag/full SHA: v0.23.0 `033963227a3b54803ae00c5ef0f0f6fe97f5549d`.
- Actual Git merge base/full SHA: `4cd6dc5832d08c21e3ed0b9f5bdfd6021227c07e`, the commit before the v0.23 release bump. The fork has 174 commits since this base.
- Target upstream tag/full SHA and provenance: v0.24.0 `0814a5599d516862ab6e1bfd5e5c09a31f76c559`, local ref `refs/upstream-release/v0.24.0`. The tag was cut from upstream main at `b4d8705dd` (2026-11-30). It has a release commit and two cherry-picked fixes: workspace file handles during transfers, and local config reads anchored to workspace directories. Upstream commits from v0.23.0 to v0.24.0: 566.
- Selected strategy: history-preserving merge in the single checkout. Replay was not used.
  - `git switch -c windows-parity/v0.24-integration 5a14531b226016f0dcaaf5d07593b85a9d0481f0`
  - `git merge --no-ff refs/upstream-release/v0.24.0` (in progress)
- Recoverable source ref: `windows-parity/v0.23-integration` stays at `5a14531b2`. Rollback is to switch back to it and delete the unpushed integration branch.
- Foreign edits, worktrees and installations to preserve: other agents edit other files during the merge. No stash, checkout, reset, add or commit is run outside the integration work.
- Worktree: `<workspace>\_evidence\upstream-pr-20261202\wt` on branch `fix/command-text-helper` (based on upstream main). It holds the upstream command-text change. It is separate from this integration and is removed after that change is pushed.
- Evidence folder: `<workspace>\_evidence\v024-integration-20261202\`.
- Current permissions: plan, merge and local commits on `windows-parity/v0.24-integration` are allowed. Pushes and manual Actions dispatch on this branch are allowed within a budget of 25 rounds (maintainer: 10 on 2026-12-02, 15 and then 20 on 2026-12-03).
- Accepted differences, exclusions and policy-blocked resources: none decided.
- Missing/partial history and evidence: none known. Pending.
- Original v0.14 contracts, later extensions and current owner mapping: see [WINDOWS-INTEGRATION-MAP.json](WINDOWS-INTEGRATION-MAP.json).

## Isolation readiness

- Central patch registry (`omnigent/_fork/`) was in place before the merge.
- Dry merge after isolation: 15 conflicting files, 0 needing source work. For comparison, v0.23 started at 70 conflicted files and had 34 after isolation.
- Conflict classes:
  - version/lock: 6 files
  - fork-edited upstream tests: 9 files
  - shared policy production code: 0
  - other: 0 (the chatStore test is listed under tests)
- Clean-merging overlap list (`isolation-footprint.ps1`) and files audited: pending.
- Overrides, wrappers and rebinding checked against target symbols/signatures: pending (post-merge registry fingerprint review).
- New upstream hooks/call sites lacking a Windows transport: pending.
- Remaining isolation deferred: pending.

## Per-file merge plan

Method for every row: take upstream, then re-apply only the listed fork items. Status values are `done`, `in progress` or `pending`.

| Path | Class | Disposition | Status |
| --- | --- | --- | --- |
| `pyproject.toml` | version-lock | Take upstream. Re-add the Windows-only `distlib>=0.4` test dependency and the `omnigent.resources.windows_launcher` package-data line. | done |
| `integrations/slack/pyproject.toml` | version-lock | Take upstream. No fork-only delta. | done |
| `sdks/python-client/pyproject.toml` | version-lock | Take upstream. No fork-only delta. | done |
| `sdks/ui/pyproject.toml` | version-lock | Take upstream. No fork-only delta. | done |
| `omnigent/version.py` | version-lock | Take upstream. | done |
| `uv.lock` | version-lock | Regenerated with the CI-pinned uv 0.13.4. The only difference from upstream is four distlib entries. Not hand-merged. | done |
| `tests/e2e_ui/conftest.py` | fork-test | Take upstream; re-apply fork hunks. | in progress |
| `tests/inner/test_claude_sdk_executor.py` | fork-test | Take upstream; re-apply fork hunks. | in progress |
| `tests/inner/test_codex_worker_containment.py` | fork-test | Take upstream; re-apply fork hunks. | in progress |
| `tests/inner/test_model_auth.py` | fork-test | Take upstream; re-apply fork hunks. | in progress |
| `tests/inner/test_sandbox.py` | fork-test | Take upstream; re-apply fork hunks. | in progress |
| `tests/inner/test_terminal.py` | fork-test | Take upstream; re-apply fork hunks (terminal tests agent). | in progress |
| `tests/runtime/harnesses/test_executor_adapter.py` | fork-test | Take upstream; re-apply fork hunks. | in progress |
| `tests/terminals/test_launch_failure_cleanup.py` | fork-test | Take upstream; re-apply fork hunks. | in progress |
| `web/src/store/chatStore.test.ts` | fork-test (web) | Port the fork test to the upstream store (OPEN-WORK W-084). | pending |

## Version/lock resolution

1. Took upstream for all six version and lock files: `pyproject.toml`, `integrations/slack/pyproject.toml`, `sdks/python-client/pyproject.toml`, `sdks/ui/pyproject.toml`, `omnigent/version.py`, `uv.lock`.
2. Re-added two fork lines in `pyproject.toml`:
   - `distlib>=0.4; sys_platform == 'win32'` in the test extra.
   - `omnigent.resources.windows_launcher` package data.
3. Regenerated `uv.lock` with the CI-pinned uv 0.13.4. The only difference from upstream is four distlib entries.
4. Sync check (`uv sync --locked --group dev --extra tracing`) and wheel content check: pending.

## Post-merge checklist

- [x] Registry fingerprint review: done in the merge commit. The content-search patches now target `omnigent/workspace_content_search.py`, and `omnigent/inner/windows_sandbox_launcher.py` handles the environment snapshot and `-I`. `tests/test_fork_patch_guards.py` and `tests/scripts/test_fork_release_tooling.py` pass locally (234 tests, `c843c2585`).
- [ ] Isolation footprint audit (`isolation-footprint.ps1`): not run. The delta audit below gives the overlap list instead.
- [x] Platform-marker audit: `audit-platform-markers.py --baseline-sha 0814a5599` exits 0 locally on `c843c2585`.
- [x] Contracts audit: `audit-windows-contracts.py --mode boundaries` returns `ok: true` with no findings (2 facade symbols, 3 frontend modules, 6 Python leaves).
- [x] Delta audit: `audit-windows-delta.py` with base v0.23.0 `033963227`, fork `5a14531b2` and target `0814a5599`. It reports 485 fork paths, 138 of them mapped, and 96 path overlaps with the 3,919 upstream changes. The overlaps are a review signal, not conflicts. The report is in the evidence folder (`delta-audit.json`).
- [x] Test conflicts resolved and re-applied (9 files): done in the merge commit. Fork assertions are kept inline or in sibling files.
- [x] chatStore test port (W-084): `chatStore.test.ts` equals upstream. The fork edits are in the harness, navigation, firstSend and externalSend tests, plus the new `chatStore.fork.test.ts`.
- [x] CI v0.24 release profile: `release-inputs.json`, `release-profiles.json`, the `fork-release-ci.yml` gates and the `platform-markers.0814.json` fixture.
- [x] Local ruff and pyrefly: the commit hooks passed on every commit. Vitest ran through the web type-check hook.
- [x] Merge commit created (`--no-ff`): `c7d89f736`.

## Shared permission and attempt budget

| Round | Permission/counting rule | Source SHA | Push/dispatch/run IDs | Outcome | Remaining |
| --- | --- | --- | --- | --- | --- |
| 1 | Push plus Fork and Lint dispatch | `c7d89f736` (merge) | fork 46977386921, lint 46977394995 | Lint green. Both contract jobs failed two fork contract tests: the backend passed an explicit `parent_environment=None` (a typing fix had made it unconditional), and the registry test passed a cwd and sandbox override that v0.24 now validates before delegating. Fixed in the next commit | 9 |
| 2 | Push plus Fork and Lint dispatch | `c0e65ab61` | fork 46980322603, lint 46980328843 | Lint green. Both contract jobs (native Windows and focused Linux) failed only `test_content_search_rejects_invalid_helper_output`: the fork assertion imported `_SEARCH_SCRIPT` from `omnigent.runner.content_search`, and v0.24 moved it to `omnigent.workspace_content_search` and added `extra_args`, `search_paths` and `time_limit` to the script header. Fixed in `c843c2585` by comparing with `content_search_script("needle")` | 8 |
| 3 | Push plus Fork and Lint dispatch | `c843c2585` | fork 47076790760, lint 47076796464 | Lint green; focused Linux and contracts green. Native Windows failed only `test_strict_mcp_early_exit_keeps_disables` (2 cases), a new v0.24 test that calls `set_disabled`, which upstream made POSIX-only (fcntl; open work W-055). Marked `posix_only` in the marker registry (`e26783281`) | 7 |
| 4 | Push plus Fork and Lint dispatch | `c186d77bf` | fork 47084840629, lint 47084845742 | Lint, focused Linux and contracts green; native Windows passed the codex step and failed one psmux test in a later step: a poll read the output file while the pane's `Add-Content` still held it open (`PermissionError`). Both pane-output polls now tolerate the open handle | 6 |
| 5 | Push plus Fork and Lint dispatch | `5685ac811` | fork 47088181528, lint 47088188350 | Lint green; the psmux fix held. Native Windows "Broader Windows unit sweep" (`tests/inner tests/runtime/harnesses`, `-X dev`, `PYTHONMALLOC=debug`) died about 4m20s after collection with no pytest summary and no JUnit file (it passed on v0.23 in 18 minutes). Locally the sweep stops at `tests/inner/test_claude_sdk_windows_static_helper_session.py::test_windows_static_key_gateway_completes_real_sdk_turns`: the SDK turns succeed, then the process stops in cleanup without a result. The test file is unchanged from v0.23. Cause: a console-wide CTRL_BREAK from the fork's `terminate_tree` (see "Fix after round 5") | 10 (budget raised to 15) |
| 6 | Push plus Fork and Lint dispatch | `dcd03a78e` | fork 47113690411, lint 47113697222 | Lint, focused Linux and both terminal-contract jobs green; the CTRL_BREAK fix held. Native Windows was cancelled at its 35-minute job limit while the broader sweep ran (21 minutes into the sweep; v0.23 needed 30 of 35 minutes for the whole job). The interrupted JUnit artifact shows 6,672 cases, 83 failures and 12 errors in 8 files, all in tests new or changed in v0.24 (see "Fix after round 6") | 9 |
| 7 | Push plus Fork and Lint dispatch | `a1213aa02` | fork 47123470128, lint 47123476153 | All green: Lint, both terminal-contract jobs, focused Linux, native Windows (broader sweep 6,633 tests, 0 failures, 0 errors, 557 skipped, 20.5 minutes; job 32m50s of 50) and both Windows artifact builds | 8 |
| 8 | Push (skill update, `AGENTS.fork.md`, records) plus Fork, Lint, Integration, E2E and Docker (`publish=false`) on one SHA | `327f8ae35` | fork 47131734656, lint 47131741520, integration 47131750029, e2e 47131757189, docker 47131762881 | Fork, Lint, Integration and Docker green (GHCR publish job skipped). E2E: 7 of 8 shards green; shard 4 failed only `test_pi_compacted_session_resumes_compacted_after_restart`, a pre-existing upstream nightly failure (accepted by the maintainer 2026-12-03, see Validation evidence) | 7 |
| 9 | Documentation push, no dispatch | `19c9d183b` | none | Final-SHA records, acceptance steps, W-100 to W-103 | 6 |
| 10 | Push plus Fork and Lint dispatch (two runs first dispatched by mistake on `19c9d183b` after a failed push, cancelled within a minute) | `2930a4665` | fork 47147664570, lint 47147670682 | Self-hosted MSI update client (W-102), identifier scrub; all green | 5 |
| 11 | Push plus Fork, Lint and Docker (`publish=false`), then Integration, E2E and E2E UI on the same SHA | `54007f011` | fork 47156341564, lint 47156349126, docker 47156357159, integration 47157839665, e2e 47157848958, e2e-ui 47161919311 | Release source. Lint, Docker and Integration green; E2E green except the accepted W-103 test (same as round 8). E2E UI was missing from the v0.24 validation until this round (v0.23 ran it). Fork green. E2E UI failed four native Claude/Codex tests (`test_native_codex_side_chat` desktop and mobile, two `test_claude_model_picker` cases) that fail identically on upstream main schedule 47072746422, so they are upstream baseline, not fork regressions | 4 |
| 12 | Push plus all six workflows | `82e03ec72` | fork 47173826523, lint 47173833104, integration 47173839795, e2e 47173847134, e2e-ui 47173855432, docker 47173863533 | Fork, Lint, Integration and Docker green. E2E: only W-103. E2E UI: the four upstream-baseline tests plus a flake in the fork-edited `test_native_claude_login_slash_dead_end.py` (the mock's own `/login` reply quoted by a background request), fixed in round 13 | 8 |
| 13 | Push plus all six workflows; one failed-job rerun | `e87c4a4d6` | fork 47186051699 (attempt 2), lint 47186057711, integration 47186064372, e2e 47186072180, e2e-ui 47186079906, docker 47186087314 | **Final-SHA validation.** All green except E2E UI's four upstream-baseline tests (two `test_claude_model_picker.py`, two `test_native_codex_side_chat.py`; upstream main schedule 47072746422 fails the same). Fork attempt 1 failed `test_windows_psmux_backend_strips_runner_auth_secrets` (5 s pane poll on a slow runner; passes locally in under 1 s); widened in round 14. E2E green with upstream `86168e8eb` (W-103 closed); the login dead-end flake fix passed | 7 |
| 14 | Push plus Fork and Lint | see handover | | Documentation and the psmux pane poll window; the release stays on `e87c4a4d6` | 6 |

Budget set by the maintainer on 2026-12-02: 10 remote rounds for this release, raised to 15 on 2026-12-03 after round 5 to 20 after round 12, and to 25 on 2026-12-04 after round 17 (pushes plus manual Actions dispatches on `windows-parity/v0.24-integration`). Rounds are counted per push plus its dispatches.

## Improvements after round 3 (2026-12-03)

Local commits on top of `c843c2585`, validated in round 4:

| Commit | Change | Effect |
| --- | --- | --- |
| `0e684c0af` | `model_auth` provenance check refuses with `PermissionError` without POSIX user ids (W-094) | Windows reports "provider authentication required" instead of an `AttributeError` |
| `973249b39` | Registry wraps property getters; `AcpCliHarness.login_command` and `OpenClawAgentEntry.command_line` become patches (W-089) | 2 upstream source files back to the release text |
| `e26783281` | Marker registry: class and parametrized-case targets; W-055, W-096, signer-home and copy-on-write entries | Inline markers leave 2 upstream test files; `[missing]` content-search case still runs on Windows |
| `44e053051` | Fork-added tests move to `*_windows.py` / `*_fork.py` siblings (W-087); siblings added to fork-owned CI lists; update-check Windows test fixed for v0.24's `env` argument | 15 upstream test files: 691 to 94 fork-added lines, 5 identical to the release |

Trial merge with upstream `main` (`88e22ad55`, 177 commits after v0.24.0): 6 conflicts, all version or lock files; patch guards pass on the merged tree (199).

## Fix after round 5 (2026-12-03)

- **Symptom:** the single test exits with `0xC000013A` (`STATUS_CONTROL_C_EXIT`) about one second
  after its last turn, with no faulthandler dump; a parent PowerShell received the same break. The
  v0.23 tree passes the same test on the same Claude CLI.
- **Cause:** v0.24's `ClaudeSDKExecutor.close()` runs its cleanup in a new task, so
  `_disconnect_client_state` never matches the connecting task and force-closes the still-running
  CLI instead of disconnecting it. Force-close calls `_proc.terminate_tree`, whose fork-added
  Windows branch (W-shutdown) sent `CTRL_BREAK_EVENT` to the CLI PID. The SDK spawns the CLI
  without `CREATE_NEW_PROCESS_GROUP`, and for a PID that leads no group Windows delivers the break
  to every process on the console, including pytest. A stack-tracing `os.kill` probe confirmed
  this call chain.
- **Fix:** `omnigent/inner/_windows_shutdown.py` records children known to lead their own console
  group; `terminate_tree` sends CTRL_BREAK only to those and uses the existing census termination
  for any other process. A registry patch on `HarnessProcessManager._spawn_harness_process` (the
  only CTRL_BREAK consumer, spawned with `spawn_kwargs()`) records the harness runner.
- **Tests:** `tests/inner/test_windows_shutdown.py` gains an unregistered-child unit test, a
  PID-binding test, a spawn-wrapper test, and a real Windows test in a private hidden console. The
  unit test and the real test fail without the guard (`[4242] == []`; helper exit `3221225786`)
  and pass with it (27 passed). The SDK session test passes (1 passed, 3.5 s), and the
  `test_claude_sdk_windows_*` group shows only the pre-existing local ACL failure.
  `tests/test_fork_patch_guards.py`: 213 passed.
- **Local-only, pre-existing:** `test_windows_key_file_has_a_protected_current_user_acl` fails on
  this machine at the v0.23 tree too (`5a14531b2`, temporary worktree `..\omnigent-wt-v023`).
- **Instructions:** `AGENTS.md` gains a fork section, "Windows shell and search" (requested by the
  maintainer), which makes it a fork-edited upstream file for later syncs.

## Fix after round 6 (2026-12-03)

Sources: the round 6 JUnit artifact (`broader-windows-dcd03a78e…`), a local sweep (18m52s; 234
failing cases, 153 of them only because this machine could not create symlinks), and a rerun with
Developer Mode on (101 left, matching CI apart from local-only `sh`, ACL and `.pth` cases).

- **Job limit:** `windows-native` `timeout-minutes` 35 → 50. v0.24 selects 6,653 sweep tests
  (v0.23: 5,587). The workflow policy test pins the new value for that one job only, and a probe
  confirmed that an unacknowledged timeout change still fails it.
- **Product fix:** `pi_claude_plugins._read_bytes` refused symlinks only through `O_NOFOLLOW`, which
  Windows lacks, so a symlinked plugin `package.json` was read. A registry wrapper
  (`windows_pi.wrap_read_bytes_refusing_links`) refuses it with an `lstat` first. The upstream case
  `test_unusable_metadata_is_skipped_without_blocking[package-symlink]` and the new
  `tests/inner/test_pi_claude_plugins_windows.py` fail without it.
- **Scoped to POSIX (64 registry entries, 93 cases):** upstream v0.24 features or assumptions that
  do not apply on Windows, each with a stated reason. Upstream skips Pi plugin commands on Windows;
  Claude model access has no Windows design (W-082, W-098); upstream refuses sandboxed Claude SDK
  workers on job objects; contained bundle skills need `O_NOFOLLOW`; the launcher-runtime checks
  belong to the `linux_bwrap`/`darwin_seatbelt` backends only (`_SPAWN_WRAP_BACKENDS`); POSIX path
  strings, `~user` expansion and `echo` spacing. `tests/inner/test_os_env_windows.py` keeps the
  explicit-retry contract covered in `cmd.exe` syntax.
- **Checked and rejected:** a sub-agent reported that the `.pth` launcher validation breaks every
  Windows install (pywin32 adds `import pywin32_bootstrap`). It runs only for the POSIX spawn-wrap
  backends, so Windows job-object launches never reach it.
## Validation evidence

| Source SHA | Platform/selection | Exact command/run URL | Passed/skipped/deselected/errors | Raw summary/JUnit | Limits |
| --- | --- | --- | --- | --- | --- |
| `327f8ae35` | Fork release validation (Windows native, focused Linux, contracts, artifacts) | https://github.com/MusicPartner/omnigent/actions/runs/47131734656 | broader Windows sweep 6,633 tests, 0 failures, 0 errors, 557 skipped (20.7 min) | `broader-windows-327f8ae35…` JUnit | sweep console output is not in the job log (W-099) |
| `327f8ae35` | Lint | https://github.com/MusicPartner/omnigent/actions/runs/47131741520 | green | job log | none |
| `327f8ae35` | Integration | https://github.com/MusicPartner/omnigent/actions/runs/47131750029 | green | job log | none |
| `327f8ae35` | E2E (full pass including nightly, 8 shards) | https://github.com/MusicPartner/omnigent/actions/runs/47131757189 | 7 shards green; shard 4: 122 passed, 1 failed, 31 skipped | shard logs and server logs artifact | accepted exception below |
| `327f8ae35` | Docker build, `publish=false` | https://github.com/MusicPartner/omnigent/actions/runs/47131762881 | build and smoke green; publish job skipped | `omnigent-server-327f8ae35…` image (kept until 2026-12-10) | not published |

- Accepted exception (maintainer, 2026-12-03): `tests/e2e/test_pi_compact_restart_resume.py::test_pi_compacted_session_resumes_compacted_after_restart` fails with "maximum context length is 32768 tokens, however you requested 33676 tokens". Upstream's scheduled full E2E fails on the same test with the same error every day since at least 2026-11-26 (runs 47072284463, 46847218759); the test is unchanged since v0.23, the fork's Pi changes do not touch context handling on Linux, and the Pi CLI is pinned at 1.3.0. Not skipped or weakened; watched as W-103.
- Input closure: round 8 (`327f8ae35`) differs from the fully green round 7 (`a1213aa02`) only in `.claude/skills/omnigent-release-integration/**`, `AGENTS.md`, `AGENTS.fork.md` and two files under `docs/windows/`; round 8 re-ran every workflow on its own SHA anyway.
- Earlier runs are not relabeled: rounds 1 to 7 stay results for their own SHAs.
- Local-only, not CI: the key-file ACL test fails on this workstation at v0.23 too; `test_shell_impl_timeout_includes_exit_code` resolves `bash` to the WSL launcher on this workstation and is not run locally (handover environment notes).

## Human acceptance

- Fresh Claude/Codex/Copilot sessions and supported economical models: pending.
- Other-drive/space/Unicode workspace, breadcrumbs and worktrees: pending.
- Two-pane short/multiline/large paste and chat resume: pending.
- Native shell command, Stop Session and follow-up: pending.
- Desktop Quit, owned descendant exit and independent CLI survival: pending.
- Image/ZIP reads and Stop/resume in the actual vendor sandbox: pending.
- Unperformed checks and intentional support limits: pending.

## Handover

- Final refs, topic dispositions and differences: pending.
- Workspace state after cleanup (`git worktree list`, `git branch -vv`, stashes, `git status --short`): pending.
- Worktrees/branches/stashes created in this integration and whether each was removed: the upstream command-text worktree is removed after its change is pushed.
- Next exact step: finish the test conflicts, the registry fingerprint review and the CI release profile, then run the post-merge checklist.
- Remaining permissions/attempts and decisions: 10 rounds approved 2026-12-02; none used.
- Config/data backup and rollback without downgrading migrated databases: pending.
- Superseded assumptions and evidence: none yet.
