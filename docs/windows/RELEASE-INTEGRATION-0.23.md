# Windows release integration record: upstream v0.23.0

Status: planning only. No merge has run and the integration branch does not exist yet.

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
- Current permissions: local implementation, commits and pushes to `windows-parity/v0.23-integration` are allowed. GitHub Actions is disabled repo-wide; the user triggers runs manually. No PR and no promotion to `main`. No WSL.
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

- [ ] Wire `add_scheduled_run_header` into `build_tcp_runner` in `omnigent/server/windows_runner_transport.py`, or reuse `runner/transports/tcp.py:183`.
- [ ] Add Windows rewrites for v0.23 relay curl, `turn_end_hook` and context sh-guard hooks in `windows_hooks.py`. Until then they log "No Windows rewrite".
- [ ] `_codex_stop` in `runner/native/interrupt.py`: pass `confirmed_cancellation=True` after strict teardown.
- [ ] `inner/os_env.py`: tmpdir chain (`create_private_tmpdir` on Windows before launch), `launch` op after the new `git` branch, Windows early-exit stderr path (`os.set_blocking` needs Python 3.12+).
- [ ] `harnesses/codex_native/app_server.py`: Windows hook early return precedes the guarded hook command; `windows.sandbox` append runs after the `config_overrides` reassignments in launch.
- [ ] `inner/codex_executor.py`: `_stage_codex_home()` precedes the `brokered_gateway` block; `codex_skill_sources()` now returns `CodexSkillSources`.
- [ ] `web/src/shell/WorkspacePicker.tsx` and `NewChatDialog.tsx`: `C:\` path handling; grep new web code for `startsWith("/")` and `split("/")`; re-run `hostPaths` tests.
- [ ] `web/electron/src/main.js`: `quitCleanupTimeoutMs` (130000 on win32) is the variable the v0.23 quit path uses.
- [ ] `cli_config.py`: tmux >= 3.3 check must not reject psmux (reports `tmux 3.4.0`); `util/tmux_compat.py` skipped on Windows.
- [ ] `runner/environment_filesystem.py`: `_python_shell_command` callers, including the `content_search.py` import.
- [ ] `spec/parser.py`: tcp_egress still rejected on Windows; `allow_network` defined before use.
- [ ] `runner/native/orchestration.py`: `native_terminal_supported()` gate and `env_unset.extend(psmux_claude_env_unset())` still apply.
- [ ] `harness_readiness.py`: cache-key hunk re-checked against v0.23 reshaped code.
- [ ] `cursor_executor.py`: `AF_UNIX` and `os.getuid` smoke on Windows.
- [ ] psmux dead-pane probe: `display-message -p "#{pane_dead} #{pane_dead_status}"` with `remain-on-exit` (not verified in review).
- [ ] Run `.github/scripts/ci/audit-platform-markers.py`, `audit-windows-contracts.py` and `audit-windows-delta.py`.
- [ ] Re-diff `docker-build.yml`, `lint.yml`, `windows.yml` and `.github/scripts/merge-ready/required.sh` against v0.23 (fork +84, +1, +7, +3).
- [ ] Re-run `tests/terminals/test_windows_psmux.py` and claude readiness tests.

## Shared permission and attempt budget

| Round | Permission/counting rule | Source SHA | Push/dispatch/run IDs | Outcome | Remaining |
| --- | --- | --- | --- | --- | --- |
| 0 | Remote rounds: 5 allowed | `16ec98109c286b6d9046ab671e253080711f0c20` | none | none used | 5 remaining |

## Validation evidence

| Source SHA | Platform/selection | Exact command/run URL | Passed/skipped/deselected/errors | Raw summary/JUnit | Limits |
| --- | --- | --- | --- | --- | --- |

## Failure classification

| Node/job | Observed failure | Pristine-target result | Classification/evidence | Fix | Attempts | Remaining decision |
| --- | --- | --- | --- | --- | --- | --- |

## Artifact and runtime identity

- Build run/source SHA and immutable download URLs:
- Core/client/UI versions and packaged-module comparisons:
- Desktop source/mode/signing/architecture:
- Clean-wheel imports and disposable install/uninstall:
- Exact executable/launch command, version and instance UI URL:
- Later changes invalidating older evidence:

## Human acceptance

- Fresh Claude/Codex/Copilot sessions and supported economical models:
- Other-drive/space/Unicode workspace, breadcrumbs and worktrees:
- Two-pane short/multiline/large paste and chat resume:
- Native shell command, Stop Session and follow-up:
- Desktop Quit, owned descendant exit and independent CLI survival:
- Image/ZIP reads and Stop/resume in the actual vendor sandbox:
- Unperformed checks and intentional support limits:

## Handover

- Final refs, topic dispositions and differences:
- Workspace state after cleanup (`git worktree list`, `git branch -vv`, stashes, `git status --short`):
- Worktrees/branches/stashes created in this integration and whether each was removed:
- Next exact step and active run IDs: create `windows-parity/v0.23-integration` from `16ec98109c28`, run the merge, resolve per the table above.
- Remaining permissions/attempts and decisions:
- Config/data backup and rollback without downgrading migrated databases:
- Superseded assumptions and evidence: the isolation review's HEAD `931941343` and its 34-file conflict count.
