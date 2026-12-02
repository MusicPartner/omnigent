# Windows release integration record: upstream v0.23.0

Status: merged (`0086c554b`); latest validated checkpoint `50a9a3f7b` (rounds 17-18: fork, Lint, Integration, E2E, Docker all green); human acceptance pending. The sections below "Post-merge semantic checklist" were written before the merge and are kept as the plan of record.

## Scope and refs

- Date, operator and request: 2026-12-01; coding agent; documentation and planning request. No code edits, commits, pushes, stashes or checkouts.
- Fork source branch/full SHA: `windows-parity/v0.20-isolation-p3-p5` at `16ec98109c286b6d9046ab671e253080711f0c20`.
- Previous upstream stable tag/full SHA: v0.20.0 `bfd8ab5624e34aa72c01fb451e11c2a0e1aae3ee`.
- Actual Git merge base/full SHA: `82e771b99df260c5034183952c6af41a30435000` (parent of the v0.20 tag commit, not the tag). This is why version, lock and pyproject files conflict even where the fork changed nothing.
- Target upstream tag/full SHA and provenance: v0.23.0 `033963227a3b54803ae00c5ef0f0f6fe97f5549d`, local ref `refs/upstream-release/v0.23.0`.
- Selected strategy: history-preserving merge in the single checkout. Replay was not evaluated.
  - `git switch -c windows-parity/v0.23-integration 16ec98109c286b6d9046ab671e253080711f0c20`
  - `git merge --no-ff 033963227a3b54803ae00c5ef0f0f6fe97f5549d` (add `--no-commit` to stage fixes before the merge commit)
- Sub-agents: Claude Haiku 5.5 (copilot) for bulk work; Claude Sonnet 5.5 (copilot) for complex work.
- Worktrees: none beyond the main checkout. One temporary baseline worktree may be created for test comparison and must be removed afterwards.
- Recoverable source ref: `windows-parity/v0.20-isolation-p3-p5` stays at `16ec98109`. Rollback is to switch back to it and delete the unpushed integration branch.
- Foreign edits to preserve: another agent is editing tests concurrently. Do not stash, checkout or reset those paths.
- Current permissions: local implementation, commits and pushes to `windows-parity/v0.23-integration` are allowed. GitHub Actions is enabled; runs are dispatched manually (`gh workflow run`) on this branch, only for affected workflows, within the round budget below. No PR and no promotion to `main`. No WSL.
- Accepted differences, exclusions and policy-blocked resources: none decided.
- Missing/partial history and evidence: the isolation review (`_evidence/v023-integration-20261201/review/isolation-review.md`) cites HEAD `931941343` and predates the fixes listed under Isolation readiness.
- Original v0.14 contracts, later extensions and current owner mapping: not re-audited here; see [WINDOWS-INTEGRATION-MAP.json](WINDOWS-INTEGRATION-MAP.json).

## Isolation readiness

- Dry-merge conflicted files after fixes: 32 (`_evidence/v023-integration-20261201/fixes-coord/dry-merge-conflicts-after-fixes.txt`). The earlier review listed 34; `runner/_entry.py` and `runner/routing.py` no longer conflict.
- Conflict blocks from the working-copy 3-way check (`show-conflict-hunks.ps1`, reports under `_evidence/v023-integration-20261201/plan/hunks/`): `cli.py` 1, `claude_native/bridge.py` 5, `chatStore.ts` 1, `codex_native/process_registry.py` 0.
- Conflict classes: version/lock 7, shared-policy production 3, other 1 (`chatStore.ts`), fork-edited tests 21.
- Open item: `process_registry.py` is listed by `git merge-tree` but the working-copy check reports 0 blocks. Re-run both at merge time. If it still conflicts, use the row below.
- Overrides, wrappers and rebinding (review section 4):
  - `native/tool_observer_hook.py` module-end `hook_settings` rebinding breaks: v0.23 passes `wrap_python=`. Fix: wrapper accepts `**kwargs` (fixed on the fork branch; keep).
  - `claude_native/bridge.py` Windows hook overrides broke on the removed `framework_context_*` names. Fix: one post-pass `windows_hooks.windows_hook_settings` (fixed on the fork branch; keep).
  - All other anchors in review section 4 resolve in v0.23.
- New upstream hooks/call sites lacking a Windows transport:
  - `add_scheduled_run_header` is not wired into `build_tcp_runner` (see checklist).
  - v0.23 relay curl, `turn_end_hook` and context sh-guard hooks have no Windows rewrite yet.
- Fixed on the fork branch and kept: `_runner_transport` fork code moved to `omnigent/server/windows_runner_transport.py`; `_python_script_command` name restored (no rename).
- Remaining isolation deferred: psmux pane-liveness probe migration in `bridge.py` (review section 5). Do it during the `bridge.py` resolution. Cursor POSIX-only code is smoke-tested only.

## Per-file merge plan

Fork delta is `git diff bfd8ab5624e3 16ec98109c28 -- <file>`. Hunk reports: `show-conflict-hunks.ps1 -Path <file> -Target refs/upstream-release/v0.23.0`. Churn below is `+added/-deleted` since v0.20.0.

Method for every row: take upstream (`git checkout --theirs -- <file>` during the merge), then re-apply only the listed fork items.

| Path | Class | Resolution | Verification |
| --- | --- | --- | --- |
| `.pre-commit-config.yaml` | version-lock | Take upstream. Re-apply `.venv/bin/python` to `uv run` only in hooks upstream still runs through the venv path (+10/-10). | `just lint-all`; `sync-version-py` hook |
| `pyproject.toml` | version-lock | Take upstream version and deps. Re-apply `distlib>=0.4; sys_platform == 'win32'` in the test extra and the `omnigent.resources.windows_launcher` package-data line. Drop setuptools/license edits unless the wheel build needs them (+6/-2). | `uv sync --locked --group dev --extra tracing`; check wheel contains `windows_launcher` |
| `integrations/slack/pyproject.toml` | version-lock | Take upstream 0.23.0. No fork-only delta. | `uv sync --locked` |
| `sdks/python-client/pyproject.toml` | version-lock | Take upstream 0.23.0. No fork-only delta. | `uv sync --locked` |
| `sdks/ui/pyproject.toml` | version-lock | Take upstream 0.23.0. No fork-only delta. | `uv sync --locked` |
| `omnigent/version.py` | version-lock | Take upstream 0.23.0 (version bump only). Let `sync-version-py` confirm. | `sync-version-py` hook; import `omnigent.version` |
| `uv.lock` | version-lock | Take upstream, then `uv lock` and `just normalize-locks`. Never hand-merge (fork delta +149/-98). | `uv sync --locked --group dev --extra tracing` |
| `omnigent/cli.py` | shared-policy | Take upstream (`_record_daemon_stop_requested` wrapped in `contextlib.suppress`). Re-add the Windows `stop_process` call after it (+59/-6; 1 block). | CLI daemon-stop tests (locate via grep for `_record_daemon_stop_requested`) |
| `omnigent/harnesses/claude_native/bridge.py` | shared-policy | Take upstream. Keep the single `windows_hooks.windows_hook_settings` post-pass and remove per-hook `IS_WINDOWS` overrides. Re-apply the psmux pane probe (review section 5) and `_pin_runner_tmpdir` (+146/-40; 5 blocks). | `tests/harnesses/claude_native/test_claude_native_windows_hook_rewrite.py`, `test_claude_native_windows_hooks.py`, `test_windows_hook_transport.py`, `test_claude_native_bridge.py` |
| `omnigent/harnesses/codex_native/process_registry.py` | shared-policy | Take upstream. Keep the 7-line `if os.name == "nt": return reap_windows_codex_processes_for_state_dir(...)` before `_live_codex_app_server_processes(state_dir)` (+9/-0). | `tests/harnesses/codex_native/test_windows_process_cleanup.py` |
| `web/src/store/chatStore.ts` | other (general, not Windows) | Resolve to `failStreamReadiness(controller, ...)` then `releaseOwnedStreamSlot(id, controller)`. Keep fork readiness helpers (+116/-1; 1 block). | `web/src/store` chatStore vitest suite |
| `dev/lint/session_list_visibility.test.mjs` | fork-test | Take upstream; re-apply fork hunks (+9/-7). | `node --test dev/lint/session_list_visibility.test.mjs` |
| `tests/e2e_ui/chat/test_claude_model_picker.py` | fork-test | Take upstream; re-apply fork hunks (+16/-13). | Playwright e2e_ui picker test |
| `tests/harnesses/claude_native/test_claude_native.py` | fork-test | Take upstream; re-apply fork hunks (+10/-3). | run file |
| `tests/harnesses/claude_native/test_claude_native_bridge.py` | fork-test | Take upstream; re-apply fork hunks (+449/-111, about 62 Windows-marked lines). Move Windows-only cases to a sibling `_windows` file where possible. | run file |
| `tests/harnesses/claude_native/test_claude_native_hook.py` | fork-test | Take upstream; re-apply fork hunks (+39/-9). | run file |
| `tests/harnesses/codex_native/app_server/test_router_hooks.py` | fork-test | Take upstream; re-apply fork hunks (+23/-1). Check Windows early return precedes the guarded hook. | run file |
| `tests/harnesses/codex_native/test_codex_native_bridge.py` | fork-test | Take upstream; re-apply fork hunks (+4/-0). | run file |
| `tests/inner/test_codex_executor.py` | fork-test | Take upstream; re-apply fork hunks (+112/-8). Check `_stage_codex_home()` ordering. | run file |
| `tests/inner/test_codex_worker_containment.py` | fork-test | Take upstream; re-apply fork hunks (+13/-6). | run file |
| `tests/inner/test_os_env.py` | fork-test | Take upstream; re-apply fork hunks (+9/-1). Check tmpdir and `launch` ordering. | run file |
| `tests/inner/test_pi_executor.py` | fork-test | Take upstream; re-apply fork hunks (+37/-12). | run file |
| `tests/inner/test_terminal.py` | fork-test | Take upstream; re-apply fork hunks (+201/-11; 25 Windows-marked lines). | run file |
| `tests/runner/test_app_claude_native_launch_args.py` | fork-test | Take upstream; re-apply fork hunks (+3/-0). | run file |
| `tests/runner/test_app_sessions_native_events_lifecycle.py` | fork-test | Take upstream; re-apply fork hunks (+13/-81). No Windows markers; check whether v0.23 made the removals redundant. | run file |
| `tests/runner/transports/ws_tunnel/test_transport.py` | fork-test | Take upstream; re-apply fork hunks (+16/-1). | run file |
| `tests/server/integration/mock_llm_server.py` | fork-test | Take upstream; re-apply fork hunks (+6/-1). | run file |
| `tests/terminals/test_registry.py` | fork-test | Take upstream; re-apply fork hunks (+81/-6). No Windows markers (general fork fix); keep. | run file |
| `tests/test_acp_cli_harnesses.py` | fork-test | Take upstream; re-apply fork hunks (+16/-2). | run file |
| `web/electron/test/omnigent_cli.test.js` | fork-test | Take upstream; re-apply fork hunks (+151/-8). No Windows markers; keep. | `node --test web/electron/test/omnigent_cli.test.js` |
| `web/electron/test/server_manager.test.js` | fork-test | Take upstream; re-apply fork hunks (+172/-4). Move about 13 Windows-marked cases to a `.windows.test.js` sibling where possible. | `node --test web/electron/test/server_manager.test.js` |
| `web/src/shell/TerminalsPanel.test.tsx` | fork-test | Take upstream; re-apply fork hunks (+26/-1). | `pnpm exec vitest run web/src/shell/TerminalsPanel.test.tsx` |

## Version/lock resolution

Fork-only deltas are `git diff bfd8ab5624e3 16ec98109c28 -- <file>`. The `82e771b..bfd8ab5` release bumps are not fork work.

| File | Fork-only delta since v0.20.0 tag | Classification |
| --- | --- | --- |
| `pyproject.toml` | `distlib>=0.4` win32 test dep; `windows_launcher` package-data; setuptools `>=77`, `license`/`license-files`, dropped license classifier | distlib and package-data: real Windows pin/dependency, reapply. setuptools/license: packaging metadata, take upstream unless the wheel build fails. |
| `.pre-commit-config.yaml` | `.venv/bin/python` replaced by `uv run` in 9 hooks | fork-only hook tooling, reapply only where upstream still uses the venv path |
| `integrations/slack/pyproject.toml` | none | version bump, drop (take upstream 0.23.0) |
| `sdks/python-client/pyproject.toml` | none | version bump, drop |
| `sdks/ui/pyproject.toml` | none | version bump, drop |
| `omnigent/version.py` | none | version bump, drop |

Procedure:

1. Take upstream for the version/lock files above (`git checkout --theirs --`).
2. Reapply the `pyproject.toml` and `.pre-commit-config.yaml` items listed.
3. Run `uv lock`, then `just normalize-locks`. Do not hand-merge `uv.lock`.
4. Run `uv sync --locked --group dev --extra tracing`.

## Post-merge semantic checklist

- [x] Wire `add_scheduled_run_header` into `build_tcp_runner` in `omnigent/server/windows_runner_transport.py` (`b2b2d2411`).
- [x] Add Windows rewrites for v0.23 relay curl, `turn_end_hook` and context sh-guard hooks in `windows_hooks.py` (verified complete at merge).
- [x] `_codex_stop` in `runner/native/interrupt.py`: pass `confirmed_cancellation=True` after strict teardown.
- [x] `inner/os_env.py`: tmpdir chain verified; fork `elif IS_WINDOWS` at line 639 is now redundant with upstream lazy creation (retirement candidate).
- [x] `harnesses/codex_native/app_server.py`: hook early return and `windows.sandbox` ordering verified.
- [x] `inner/codex_executor.py`: `_stage_codex_home()` ordering and `CodexSkillSources` callers verified.
- [x] `web/src/shell/WorkspacePicker.tsx` and `NewChatDialog.tsx`: verified; upstream `ChatMarkdown.tsx`/`WorkspaceMarkdownImage.tsx` `startsWith("/")` only skip linking Windows paths (cosmetic).
- [x] `web/electron/src/main.js`: `quitCleanupTimeoutMs` verified.
- [x] `cli_config.py`: Windows never reaches `tmux_unavailable_reason`; one warn-only path.
- [x] `runner/environment_filesystem.py`: callers use `_python_script_command`.
- [x] `spec/parser.py`: tcp_egress rejected on Windows; `allow_network` defined before use.
- [x] `runner/native/orchestration.py`: gate and `psmux_claude_env_unset()` still apply.
- [x] `harness_readiness.py`: cache key verified.
- [x] `cursor_executor.py`: `AF_UNIX`/`getuid` only behind `_policy_gate_supported()` (false on Windows).
- [x] psmux dead-pane probe: v0.23 single-call `list-panes ; capture-pane` verified on psmux 3.4.0 (live `0 0`, retained dead `1 0`, missing target rc 1); exit status remains a placeholder.
- [x] Run `.github/scripts/ci/audit-platform-markers.py` (passes); contracts and delta audits run in fork CI.
- [x] Re-diff `docker-build.yml`, `lint.yml`, `windows.yml`, `required.sh`: fork additions still needed; `docker-build.yml` `image_tag` default `0.20.0.mp` is stale.
- [x] Re-run `tests/terminals/test_windows_psmux.py` and claude readiness tests (round 7 Native Windows job, run 46722002762: "psmux terminal backend tests" and readiness steps green).
- [x] Follow-up: `runner/app.py` pane reaper now probes the instance's tmux target (B2, `b6674b445`).

## Shared permission and attempt budget

| Round | Permission/counting rule | Source SHA | Push/dispatch/run IDs | Outcome | Remaining |
| --- | --- | --- | --- | --- | --- |
| 0 | Remote rounds: 5 allowed | `16ec98109c286b6d9046ab671e253080711f0c20` | none | none used | 5 remaining |
| 1 | Manual dispatch, all six workflows | `e20189db6` | fork 46653953774, lint 46653979346, integration 46653985488, e2e 46653991408, e2e-ui 46653998082, docker 46654005952 | Lint, Integration, E2E, Docker (`publish=false`) green; fork contract-node check failed; E2E UI 4 failures | superseded by the 2026-12-01 directive: dispatch only affected workflows |
| 2 | Fork and lint | `b2b2d2411` | fork 46657595382, lint 46657601439 | lint green; fork: launch-status fake lacked `to_thread` | |
| 3 | Fork | `41bd4cfa2` | 46661810372 | fork: paste payload expectation (`b"hello\r"`) | |
| 4 | Fork | `269a69ccb` | 46662946742 | contracts green; portable Codex/Pi group: v0.23 drift on Windows and Linux | |
| 5 | Fork | `9a77c9590` | 46670930828 | portable group green; spill and shutdown-CLI fakes | |
| 6 | Fork and E2E UI | `bb905e76f` | fork 46675781174, e2e-ui 46675787975 | contracts and all release groups green on both OSes; Linux focused integration 1 failure; Windows broad sweep 13 failed + 36 errors (JUnit 5,677 cases); E2E UI only the upstream-red side-chat test | |
| 7 | Fork | `e9d562e00` | 46722002762 | **all six jobs green**: contracts (both OSes), focused Linux, Native Windows (broad sweep 5,641 tests, 0 failed, 0 errors, 317 skipped), CLI bundle and desktop artifact builds | |
| 8 | Lint, Integration, E2E, Docker (`publish=false`) once on the final SHA | `4de5a24df` (= `e9d562e00` + handover doc only) | lint 46728294207, integration 46728299544, e2e 46728305169, docker 46728313599 | **all green.** Lint, Integration (same job set as round 1) and Docker passed first time. E2E shard 4/8 failed one test on attempt 1 and passed on a rerun of the failed jobs (attempt 2); see the failure table | v0.23 checkpoint validated; Batch B commits follow on the same branch |
| — | Budget raised by the user on 2026-12-01: up to 15 rounds in total | | | | |
| 9 | Fork and Lint | `597d11dae` (Batch B) | fork 46738720042, lint 46738726312 | lint green. Fork: Linux failed one B1 test (hand-written claim lacked the boot id; fixed `8145d5312`); Windows stable subset named job-object tests at their old path (fixed `39dc795f7`) | 6 remaining |
| 10 | Fork and Lint | `7341a46bd` (round 9 fixes, B8 slices) | fork 46742985248, lint 46742992168 | **all green**: contracts, focused Linux, native Windows, CLI bundle and desktop builds, Lint | 5 remaining |
| 11 | Fork and Lint | `524ee65d5` (isolation round 2, review fixes, push triggers removed) | fork 46864481430, lint 46864488199 | lint green. Fork: both contract jobs failed in `tests/test_native_mux.py` (fork test still patched the old `main.IS_WINDOWS` and popup `subprocess` locations); fixed `24fcc8c0c`. Local run of every CI-named test file then matched the round-10 baseline (no new failures) | 4 remaining |
| 12 | Fork and Lint | `24fcc8c0c` | fork 46868770938, lint 46868777481 | lint and both contract jobs and native Windows green; focused Linux failed two `.cmd` launcher tests that fake `os.name` on Linux (upstream builds a `WindowsPath` before the seam runs); marked `windows_only`, still run on native Windows, `810b2780d` | 3 remaining |
| — | Budget raised by the user on 2026-12-02: up to 20 rounds in total | | | | |
| 13 | Fork and Lint | `810b2780d` | fork 46874382007, lint 46874389071 | **all green**: contracts, focused Linux, native Windows, CLI bundle and desktop builds, Lint | 7 remaining |
| 14 | Integration, E2E, Docker (`publish=false`) on the final SHA | `810b2780d` | integration 46880585027, e2e 46880591482, docker 46880597947 | **green.** Integration and Docker first time. E2E shard 4/8 failed `test_pi_compact_restart_resume` on attempt 1 (the test upstream's nightly also fails in shard 4) and passed on a rerun of the failed job (attempt 2) | 6 remaining |
| 15 | Fork and Lint | `dcf635f49` (central registry, wave 1) | fork 46896398846, lint 46896406427 | **all green**, including the real Windows bundle install | 5 remaining |
| 16 | Fork and Lint | `fd1182e7f` (registry wave 2, guard tests, CI selection) | fork 46933990273, lint 46933992467 | lint, contracts and native Windows green. Focused Linux failed `tests/runner/test_content_search_windows.py::...[True-True]`: content search had lost its own flag wrapper in a review fix. Fixed in `50a9a3f7b`. A Linux-flag emulation run (every omnigent `IS_WINDOWS` forced to False on Windows) over 34 flag-patching CI test files matched the baseline | 4 remaining |
| 17 | Fork and Lint | `50a9a3f7b` | fork 46938690107, lint 46938700760 | **all green**: contracts, focused Linux, native Windows, CLI bundle and desktop builds, Lint | 3 remaining |
| — | Budget raised by the user on 2026-12-02: up to 25 rounds in total | | | | 8 remaining |
| 18 | Integration, E2E, Docker (`publish=false`) on the final SHA | `50a9a3f7b` | integration 46946267737, e2e 46946274886, docker 46946282859 | **all green on the first attempt** (E2E 11 of 11 jobs) | 7 remaining |

## Validation evidence

| Source SHA | Platform/selection | Exact command/run URL | Passed/skipped/deselected/errors | Raw summary/JUnit | Limits |
| --- | --- | --- | --- | --- | --- |
| `e9d562e00` | Fork release validation (contracts on both OSes, focused Linux, native Windows, CLI bundle and desktop builds) | run 46722002762 | all 6 jobs green; native Windows broad sweep 5,641 tests, 0 failed, 0 errors, 317 skipped | `_evidence/v023-integration-20261201/ci-round7/broader/broader-windows.xml` | dev, unsigned desktop |
| `4de5a24df` (code identical to `e9d562e00`) | Lint | run 46728294207 | green | Actions log | |
| `4de5a24df` | Integration (openai-agents) | run 46728299544 | green | Actions log | same job set as round 1 |
| `4de5a24df` | E2E, 8 shards plus the opencode harness | run 46728305169 | attempt 1: shard 4/8 had 1 failure, 119 passed, 31 skipped; attempt 2 (failed jobs only): green | `_evidence/v023-integration-20261201/ci-round8/e2e-shard4.log` | the failed test is recorded as flaky; the rerun does not prove the cause |
| `4de5a24df` | Docker build, `publish=false` | run 46728313599 | green | Actions log | image not published |

## Failure classification

| Node/job | Observed failure | Pristine-target result | Classification/evidence | Fix | Attempts | Remaining decision |
| --- | --- | --- | --- | --- | --- | --- |
| Fork "Verify the same contract nodes" | `test_launch_replaces_stale_running_entry` collected as four ids | v0.23 parametrized it (#12578) | upstream change | `compare-contract-nodes.py` with pinned fixture `contract-nodes.0339.json` (v0.23 profile only; others keep exact diff) | 1 | none |
| `test_launch_status_preparation_failure_does_not_spawn[tmux]` | fake `asyncio` lacks `to_thread` | v0.23 `launch()` calls `asyncio.to_thread` | fork test fake drift | add `to_thread` to the fake | 1 | none |
| `test_inject_user_message_buffer_failure_cleans_file_without_submitting` | expected `b"hello\r"` | v0.23 drops the trailing CR | fork test drift | expect `b"hello"` | 1 | none |
| Portable Codex/Pi group (Linux 4 errors, Windows 27 failed + 13 errors) | `_Signer` signature, `/tmp`, POSIX mode bits, `sh` helpers, `\\?\` readlink, `USERPROFILE`, extra `-c` args | v0.23 tests assume POSIX | fork fake drift and upstream POSIX semantics | Windows-aware expectations; guarantees still asserted | 1 | none |
| Pi gateway slow-helper fallback on Windows | Windows leaf raised `_GatewayAuthError` on timeout | v0.23 added `_GatewayAuthTimeout` fallback | **product: silent semantic incompatibility** | `timeout_error_type` in `pi_windows_auth.py`, passed by the append-only wrapper (`c2e831592`) | 1 | none |
| Spill / shutdown-CLI tests | fake targets bypassed by Windows leaf; record lacks `pid` | v0.23 reads `record.pid` | fork fake drift | patch Windows leaf fake; stub stop-request audit | 1 | none |
| E2E UI `test_windows_folder_pick_enables_start_session` | assertion on `title` attribute (fork edit) | upstream asserts chip text | fork test regression | assert the chip's accessible name (full path) | 1 | confirm in round 6 |
| E2E UI `test_native_codex_side_chat_*` | model search box missing | **fails in upstream's own nightly** (run 46613291803, six consecutive nights) | pre-existing upstream | none | 0 | not gating |
| E2E UI `test_native_clear_keeps_project_and_title[claude-native]` | assistant bubble never appears | fork runs shards serially; earlier test leaves 429 queue | test isolation | `reset_mock_llm` before fallbacks | 1 | passed in round 6 |
| Windows broad sweep: `test_tcp_egress` (36) | `/tmp` broker setup | new in v0.23; TCP egress unsupported on Windows | upstream POSIX mechanism | `posix_only` on the 19 broker tests; 52 parser cases still run on Windows | 1 | none |
| Windows broad sweep: ACP, Claude SDK disabled-MCP, MCP error flag, `os_env_launch`, Pi MCP mode, Pi close reap | cp1252 fake script, `shlex` inline code, POSIX `set_disabled`, `sh` exit syntax, `run_isolated` seam, mode bits, async TerminateProcess | v0.23 tests assume POSIX | fork fake drift / POSIX semantics | Windows-aware fixtures (`set_disabled_mcp_server`), guarantees kept | 1 | none |
| `test_regular_original_read_is_bounded[text]` | Windows returned an error instead of content | v0.23 required `os.O_NONBLOCK` | **product: native file-edit originals unavailable on Windows** | open with `getattr(os, "O_NONBLOCK", 0)`; regular-file, size and symlink checks unchanged (`cecee1a4c`); upstream candidate | 1 | none |
| E2E (Linux) `test_private_manager_launch_send_read_and_sharing[default-codex-native]` | 90 s poll for a codex-native reply timed out under xdist load (run 46728305169, attempt 1) | passes in upstream's nightly (its shard 4 fails a different test, `test_pi_compact_restart_resume`); passed in fork round 1 and in the rerun | flaky (timing); no Linux production code changed since round 1 | none | 1 rerun | watch in later E2E runs |
| Linux `test_tmux_commands_decode_utf8_output_on_windows` | fake answered `list-panes` only | v0.23 probes with `display-message` | fork test drift | fake answers `display-message` | 1 | none |

## Artifact and runtime identity

- Build run/source SHA and immutable download URLs: fork run 46722002762 on `e9d562e00f04f338c7a22c30f342ae577e3eaac5`; artifacts `omnigent-windows-e9d562e00f04f338c7a22c30f342ae577e3eaac5` (id 15530273750) and `omnigent-windows-desktop-e9d562e00f04f338c7a22c30f342ae577e3eaac5` (id 15531611655). Local copies under `_evidence/v023-integration-20261201/ci-round7/`.
- Core/client/UI versions and packaged-module comparisons: `omnigent`, `omnigent_client`, `omnigent_ui_sdk` 0.23.0 wheels; `SHA256SUMS.txt` matches all three; `verify-windows-bundle-provenance.py --expected-version 0.23.0 --source-sha e9d562e00… --repository-root .` returned `ok` against the checkout.
- Desktop source/mode/signing/architecture: `Omnigent Dev-0.23.0-win.zip`, sha256 `53268ed431ff1aa98092d8a04520a3f40ccb0ab79a002821288bfad718f25d5a`; embedded `omnigentSourceCommit` `e9d562e00…`, `omnigentBuild` `dev`, version 0.23.0 (`verify-windows-desktop-provenance.py` ok). Unsigned dev build; metadata is embedded, not a trusted attestation.
- Clean-wheel imports and disposable install/uninstall: run by the fork build job ("Test upstream-style artifact installer and uninstaller", provenance re-verified after install).
- Exact executable/launch command, version and instance UI URL: pending human acceptance (A6).
- Later changes invalidating older evidence: `4de5a24df` and later record commits change only `docs/windows/`; the artifacts' code input closure equals `e9d562e00`.

## Final-SHA validation (`50a9a3f7b`, central patch registry, 2026-12-02)

Fork release validation 46938690107 and Lint 46938700760 all green; Integration 46946267737, E2E 46946274886
and Docker 46946282859 (`publish=false`) all green on the first attempt. This supersedes `810b2780d` as the
validated checkpoint. Artifacts (run 46938690107, SHA-256 digests from the Actions artifact API):

| Artifact | Size (bytes) | Digest |
| --- | --- | --- |
| `omnigent-windows-50a9a3f7b97590371f553ef4db1456ecab82994e` (CLI bundle) | 16081594 | `sha256:8b82919f342bbcaf18dc6d09a8a0cab43699119f50b3a2d8c8595ebf0db0768c` |
| `omnigent-windows-desktop-50a9a3f7b97590371f553ef4db1456ecab82994e` (Electron ZIP) | 157983391 | `sha256:d045f72929c25e9bdf35116d72dd0e285888f1b476202b794ac380801958fd00` |

## Final-SHA validation (`810b2780d`, 2026-12-02)

Fork release validation 46874382007 and Lint 46874389071 all green; Integration 46880585027 green; E2E
46880591482 green on attempt 2 (shard 4 rerun once, see round 14); Docker 46880597947 green (`publish=false`).
Artifacts for human acceptance (run 46874382007, SHA-256 digests from the Actions artifact API):

| Artifact | Size (bytes) | Digest |
| --- | --- | --- |
| `omnigent-windows-810b2780d6a684bffd06093062322ae113d084b7` (CLI bundle) | 16059896 | `sha256:15e83a492505b0001e6d0045f6dbeb3118f2a4aacd22c2b4b4d427b0395e7949` |
| `omnigent-windows-desktop-810b2780d6a684bffd06093062322ae113d084b7` (Electron ZIP) | 157983403 | `sha256:3eeccd024ef2b482fec63529ac9c95ce4b7ef86b4a5c226df98f14fba0a6f0c8` |

## Human acceptance

- Fresh Claude/Codex/Copilot sessions and supported economical models:
- Other-drive/space/Unicode workspace, breadcrumbs and worktrees:
- Two-pane short/multiline/large paste and chat resume:
- Native shell command, Stop Session and follow-up:
- Desktop Quit, owned descendant exit and independent CLI survival:
- Image/ZIP reads and Stop/resume in the actual vendor sandbox:
- Unperformed checks and intentional support limits:

## Isolation round 2 (2026-12-02)

Goal: fewer fork edits in upstream-owned files, measured against the v0.23.0 tag. Round 10 was `7341a46bd`; HEAD is `524ee65d5`. All commits are pushed.

| Commit | Item | Measured change |
| --- | --- | --- |
| `1d191379f` | psmux reaper wrapper placed beside the wrapped function | `terminal.py` no longer conflicts with upstream main |
| `602b41737` | B7 Windows harness gate (`native/windows_harness_gate.py`): load-buffer harnesses not verified on psmux are blocked on Windows | new leaf; no Linux or macOS effect |
| `92b0f38ea` | I2 runner transport selection into `server/windows_runner_transport.py` | `server/app.py` 6 to 2 edits |
| `0896df72e` | I3 host daemon shutdown into `host/windows_daemon.py` | `connect.py` 9 to 5, `cli.py` 13 to 9 |
| `7cb0ea0ef` | I4 Codex overrides from `codex_native/windows_app_server.py` and `inner/codex_windows.py` | `app_server.py` 11 to 3, `codex_executor.py` 13 to 7 |
| `b49c3e288` | review fixes (see below) | no new edits in upstream files except one gate call in `orchestration.py` |
| `01f767364` | update check, resume hint, cost popup | `update_check` 5 to 3 (conflict cleared); resume hint 7 to 3; popup 16 to 10 |
| `662342c20` | terminal registry, sandbox, Claude SDK executor | registry 12 to 1, sandbox 2 to 1, `claude_sdk_executor` 4 to 2; all three conflicts with upstream main cleared |
| `169de2751` | runner interrupt, `environment_filesystem` | interrupt 6 to 3 (conflict cleared); `environment_filesystem` 17 to 11 |
| `3c06b4c75` | Claude native `main.py` and `status.py` | `main.py` 12 to 8; `status.py` 7 to 2 (conflict cleared) |
| `5d0a1c6f0` | Claude bridge | 41 to 32; the rest is mostly non-Windows fork features (workspace-trust gate, prompt-ready marker, relay-token check) |
| `d79bcc18b` | web: stream-ready handshake and pending-question sync into fork modules | `chatStore.ts` 19 to 17, `SessionUpdatesProvider` 5 to 3; both conflicts cleared |
| `234ddb868` | tests: `test_terminal` markers to the registry; fork test out of `test_sandbox` | `test_terminal` 25 to 18; `test_sandbox` conflict 2 to 1 |
| `524ee65d5` | CI: push trigger removed from `fork-release-ci` (manual dispatch and `pull_request` only); 16 new sibling tests in the Linux focused list and the Windows seam step | tooling test acknowledges the change |

### Measurements (base `refs/upstream-release/v0.23.0`)

```text
Fork edits (diff hunks) in upstream-owned omnigent/ files:
  328 at merge 0086c554b; 342 at 7341a46bd (Batch B added); 266 at 524ee65d5 (-19% vs merge); 58 files
Fork edits in upstream test files: 768 at merge; 742 now
Trial merge against upstream dev main (2691976ca): 24 conflicting files at 7341a46bd; 16 now
```

The 16 remaining conflicts: 6 version and lock files (`integrations/slack/pyproject.toml`, `omnigent/version.py`, `pyproject.toml`, `sdks/python-client/pyproject.toml`, `sdks/ui/pyproject.toml`, `uv.lock`), 1 source file (`omnigent/runner/content_search.py`), and 9 tests (`tests/e2e_ui/conftest.py`, `tests/inner/test_claude_sdk_executor.py`, `test_codex_worker_containment.py`, `test_model_auth.py`, `test_sandbox.py`, `test_terminal.py`, `tests/runtime/harnesses/test_executor_adapter.py`, `tests/terminals/test_launch_failure_cleanup.py`, `web/src/store/chatStore.test.ts`).

Largest remaining source edits: `bridge.py` 32, `environment_filesystem.py` 11, `os_env.py` 11, `native_cost_popup.py` 10, `model_catalog_store.py` 9, `cli.py` 9, `orchestration.py` 8, `claude_native/main.py` 8.

Local checks on the `524ee65d5` tree: ruff clean, pyrefly 0 errors, contracts audit ok, platform-marker audit ok (it needs the full 40-character baseline SHA), new seam tests 224 passed and 1 skipped.

### Review of `1d191379f..7cb0ea0ef`

`1d191379f`, `92b0f38ea` (one nit) and `602b41737` were clean; `602b41737` cannot affect Linux or macOS. Fixed in `b49c3e288`:

- The Codex terminal environment wrapper used `SimpleNamespace` on every platform; it now passes the environment through off Windows.
- The daemon wrappers took the binding module by name; they now receive the module object, so `python -m omnigent.cli` is safe.
- The stale daemon record is decided once on Windows, so upstream cannot re-evaluate it (TOCTOU into the POSIX signal path).
- Runner native launches now apply the harness gate (one call in `orchestration.py`).
- The gate default is read at call time, not at definition time.

Recorded as risks in [OPEN-WORK.md](OPEN-WORK.md): W-074 (Codex hook argv rebuilt in leaves), W-075 (`_MUX_AWARE_HARNESSES` and literal `"tmux"`), W-076 (runner locator wiring test), W-077 (readiness cache key and reason text), W-078 (whole-body replacements, no `functools.wraps`), W-079 (`IS_WINDOWS` read from several modules), W-080 (`setattr` sandbox override), W-081 (route-hook re-quoting). Finding F8 (direct-attach resolver always `None` in local mode) is an edge-case difference and is not tracked. New items from this round: W-082 to W-088.

## Central patch registry (2026-12-02)

Fork wrappers now come from one central package, `omnigent/_fork/`, instead of edits inside
upstream files. The mechanism and rules are in [the roadmap](WINDOWS-ISOLATION-ROADMAP.md#central-patch-registry-current-isolation-mechanism-2026-12-02).

Commits on `windows-parity/v0.23-integration`:

| Commit | Change |
| --- | --- |
| `54d98273f` | Registry `omnigent/_fork/`: post-import hook, one activation line at the end of `omnigent/__init__.py`, one `apply_main` line in `cli.py` for `python -m` |
| `689b3af13` | CI runs `tests/test_fork_patch_guards.py` |
| `ad665376e` | Topic modules |
| `2a41d9567` | Wave 2 registry hardening: injected names never crash an import; conflicting duplicate registrations raise |
| `dfbd0f839` | Claude bridge wrappers |
| `5f9f970f2` | OS environment, probes and content search. Windows probes now run Python with `-I -X utf8` |
| `952185192` | CLI, host server and cost popup |
| `0cee88907` | Runner, terminals and Claude launch; host-mux proxies |
| `3c0909264` | Codex, Pi and catalog. The catalog write override is dropped as redundant |
| `0ec49328e` | Cursor and other harnesses |
| `0d3b54f58` | Spec, platform and small modules |
| `fd1182e7f` | Guard tests and CI test selection |
| `50a9a3f7b` | Content search follows its own platform flag again (round 16 fix) |

Wave 2 ran as seven agents, one topic module each.

Review summary: an independent review of wave 2 found no Linux or macOS regression. Twelve
findings were fixed before the commit. They covered import cost, the injected-name crash risk,
`ScriptCommand` pickling, the isolated probe interpreter, the prompt-ready marker order, the
reaper double lookup, the `python -m` blind spot (now documented and guarded), proxy call
sites (now pinned), the redundant catalog override (dropped), duplicate registrations, and
call-time defaults.

Intended Windows-only behaviour changes:

- A local server stop runs sidecar cleanup when the pidfile has vanished.
- The cost popup checks for `pwsh` before it lists clients.
- Filesystem probes run Python in isolated UTF-8 mode (a hardening change).

Measurements (base `refs/upstream-release/v0.23.0`):

```text
Fork edits (diff hunks) in upstream omnigent/ files: 328 at merge 0086c554b; 266 at 524ee65d5; 149 at 50a9a3f7b (46 files; 28 files have 1-2 edits). -55% vs merge.
Fork edits in upstream test files: 742 (unchanged; next target W-087).
Trial merge against upstream dev main (2691976ca): 24 -> 16 -> 15 conflicting files; the only omnigent/ file left is omnigent/version.py.
Largest remaining source edits: claude_native/bridge.py 21, inner/os_env.py 9, native_cost_popup.py 7, cli.py 7, codex_executor.py 6, kimi_native/credentials.py 6.
Registry: 49 patches in total, 36 unguarded (injected names and module proxies).
```

## Handover

- Final refs, topic dispositions and differences:
- Workspace state after cleanup (`git worktree list`, `git branch -vv`, stashes, `git status --short`):
- Worktrees/branches/stashes created in this integration and whether each was removed:
- Next exact step and active run IDs: human acceptance on the `50a9a3f7b` artifacts (all workflows green, round 18); then test-file fork edits (W-087). Current handover: [HANDOVER-CURRENT.md](HANDOVER-CURRENT.md).
- Remaining permissions/attempts and decisions:
- Config/data backup and rollback without downgrading migrated databases:
- Superseded assumptions and evidence: the isolation review's HEAD `931941343` and its 34-file conflict count.

## PRD corrective batch B (approved 2026-12-01; same branch, after the v0.23 checkpoint)

Checkpoint validated before Batch B: `4de5a24df` (code = `e9d562e00`). Artifacts and A6 human acceptance refer to that checkpoint.

| Item | Commit | Change | Test evidence | Upstream-file footprint |
| --- | --- | --- | --- | --- |
| B1 | `0b9824742` | psmux owner claim (`psmux-owner.pid`), claim-gated psmux orphan sweep, psmux `close()` always attempts `kill-server` | `tests/terminals/test_windows_psmux_orphans.py`: 6 fail before / pass after; real psmux crash-reap test spares a foreign owner | `inner/terminal.py` +15, append-only module-end wrapper |
| B2 | `b6674b445` | pane reaper probes `instance.tmux_target`, falls back to `"main"` | `tests/runner/test_app_pane_reaper_target.py` (helper only; closure call sites not driven) | `runner/app.py` 3 lines; upstream candidate |
| B3 | `736e10435` | TEMP/TMP in `WINDOWS_ENV_PASSTHROUGH` (on Windows only) | `tests/host/test_connect_windows_env.py` fails before; upstream `test_connect.py` fails the same 28 tests on Windows with and without the change | `_platform.py` (fork-owned list) |
| B4 | `f455ffc75` | `SO_EXCLUSIVEADDRUSE` on Windows through the `host/windows_sockets.py` leaf; Claude relay back to upstream reuse on POSIX | uvicorn-style held port aliased by the old probe (fail-before shown); rebinding after TIME_WAIT verified | one call per site in `cli.py`, `local_server.py`, `bridge.py` |
| B5 | `23ef2c6e9` | `PYTHONUTF8` set with Windows-only `setdefault`; POSIX matches upstream | `tests/cli/test_host_daemon_env_windows.py` | `tests/cli/test_host_daemon_env.py` now byte-identical to upstream |
| B6 | `ef40dc69c` | eager unsandboxed Windows tmpdir `elif` retired (upstream creates it lazily); brokers start only with an active sandbox, as on POSIX | `tests/inner/test_os_env_windows_tmpdir.py` passes before and after | `os_env.py` 9 → 8 fork hunks |
| B8a | `2425f03f9` | job-object parser and validator tests moved to `*_windows.py` | collection and results identical | `tests/spec/test_parser.py` and `test_validator.py` byte-identical |
| B8b | `a2f54d363` | fork platform-marker registry (`tests/_fork_platform_markers.py`) with a stale-entry test | Windows collected/selected/skipped sets identical (653 / 427 / 226) | 13 upstream test files byte-identical; `tests/conftest.py` +1 appended line |
| CI | `3b8ff265d` | new sibling tests in focused Linux and a native Windows step | policy test acknowledges the changes | fork-only workflow |

Left open in B8: `tests/inner/test_codex_native_executor.py` has an `IS_WINDOWS` monkeypatch inside an upstream test body (portability edit; upstream candidate). B8 inventory: `_evidence/batch-b-20261201/b8/` (152 fork-edited upstream test files; 17 restored so far, counting B5's file).

Existing local Windows failures, not CI-selected and unchanged by Batch B: upstream `tests/host/test_connect.py` (28 failures, plus a `timeout(method="signal")` SIGALRM internal error), `tests/host/test_maintenance.py::test_permanent_lock_failure_does_not_retry_forever`, `tests/cli/test_host_daemon_env.py` proxy-casing cases, symlink cases without privilege (WinError 1314).
