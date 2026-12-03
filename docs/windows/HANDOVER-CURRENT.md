# Current handover: Windows fork, v0.24 integration (2026-12-03, after round 5)

Opening prompt for the next session. The v0.23 handovers are archived in
[archive/HANDOVER-v0.23-ISOLATION-2026-12-02.md](archive/HANDOVER-v0.23-ISOLATION-2026-12-02.md)
and [archive/HANDOVER-v0.23-INTEGRATION-2026-12-01.md](archive/HANDOVER-v0.23-INTEGRATION-2026-12-01.md).

## How to work in this session (read first)

The previous session stopped several times with work unfinished and asked for permission
it already had. Do not do that.

- **Keep going until a stop condition is met.** Work through "Next steps" in order without
  pausing for confirmation. Everything in those steps is already authorized (see
  "Permissions").
- **Stop conditions, the only ones:** (a) the definition of done below is met; (b) the round
  budget is used up; (c) the next action needs a permission listed as "not allowed"; (d) a
  real product decision with more than one defensible answer (state the options and your
  recommendation). Failing tests, hangs and unclear causes are not stop conditions;
  diagnose them.
- **Never end a turn on "Should I continue?"** for authorized work. If you must end a turn,
  say exactly what is still running (process, run ID) and what you will do when it
  finishes.
- **Long local runs:** start them in the background with output to a log file under the
  evidence folder, and use the time for other steps. Never wait without a timeout, and
  always know the PID you started.
- **Record as you go:** update the round table in
  [RELEASE-INTEGRATION-0.24.md](RELEASE-INTEGRATION-0.24.md) and this file before each push,
  so a context reset loses nothing.

First actions:
1. Read `AGENTS.md`, then `.claude/skills/omnigent-release-integration/SKILL.md` and
   `references/windows-lessons.md`.
2. Verify state: `git branch --show-current` is `windows-parity/v0.24-integration`,
   `git rev-parse --short HEAD` is `30355efb2` or later, and `git status --short`.
3. Continue at "Next steps" step 1.

## Definition of done for v0.24

1. One SHA on `windows-parity/v0.24-integration` with green Fork release validation and
   Lint, then green Integration, E2E and Docker (`publish=false`) on that same SHA.
2. The release record shows that final-SHA validation with run IDs, and this handover is
   updated for human acceptance.
3. Human acceptance steps (W-008, W-009) are written out for the maintainer; the maintainer
   performs them.

## State

| Item | Value |
| --- | --- |
| Branch | `windows-parity/v0.24-integration`, HEAD `30355efb2` (local commits `2459f2191`, `c84583d53`, `30355efb2` and the docs are not pushed yet) |
| Last pushed | `5685ac811` (round 5) |
| Merge commit | `c7d89f736` (parents `5a14531b2`, the v0.23 branch tip, and `0814a5599`, upstream v0.24.0) |
| Upstream refs | `refs/upstream-release/v0.24.0` = `0814a5599d516862ab6e1bfd5e5c09a31f76c559`; v0.23.0 = `033963227a3b54803ae00c5ef0f0f6fe97f5549d` |
| Remotes | `origin` (the fork) only; upstream tags live in `refs/upstream-release/*` |
| Earlier checkpoint | `windows-parity/v0.23-integration` at `5a14531b2` (validated v0.23) |
| Worktrees | `..\_evidence\upstream-pr-20261202\wt` (`fix/command-text-helper`) and `..\_evidence\upstream-pr-20261203\wt` (`fix/disabled-servers-filelock`); both pushed, keep until the upstream PRs need no local changes |

Records: [RELEASE-INTEGRATION-0.24.md](RELEASE-INTEGRATION-0.24.md) (merge, rounds, audits),
[OPEN-WORK.md](OPEN-WORK.md) (W-IDs), [SUPPORT-LIMITS.md](SUPPORT-LIMITS.md),
[UPSTREAM.md](UPSTREAM.md).

## CI rounds and budget

Budget: 15 rounds (10 set 2026-12-02, raised to 15 on 2026-12-03). A round is one push plus
its manual dispatches. **5 used, 10 left.**

| Round | SHA | Runs | Result |
| --- | --- | --- | --- |
| 1 | `c7d89f736` | fork 46977386921, lint 46977394995 | two fork contract tests failed; fixed `c0e65ab61` |
| 2 | `c0e65ab61` | fork 46980322603, lint 46980328843 | content-search transport test (moved `_SEARCH_SCRIPT`); fixed `c843c2585` |
| 3 | `c843c2585` | fork 47076790760, lint 47076796464 | new POSIX-only v0.24 test (W-055); marked `posix_only` |
| 4 | `c186d77bf` | fork 47084840629, lint 47084845742 | psmux pane-output read race; fixed `8b9f90674` |
| 5 | `5685ac811` | fork 47088181528, lint 47088188350 | Lint green; "Broader Windows unit sweep" died with no summary (see step 1) |

## Next steps (in order)

### 1. Fix the round 5 failure (the only blocker)

**What CI shows:** the "Broader Windows unit sweep" step in `.github/workflows/fork-release-ci.yml`
runs `uv run python -X dev -m pytest tests/inner tests/runtime/harnesses -m "not posix_only"
-p no:cacheprovider -vv --tb=short -ra --junitxml=broader-windows.xml` with
`PYTHONMALLOC=debug`. On round 5 the process died about 4m20s after collection with no
pytest summary and no JUnit file. The same step passed on v0.23 in 18 minutes. Read the
raw log first: `gh run view 47088181528 -R MusicPartner/omnigent --log-failed`, and find
the last test node it printed.

**What is known locally** (evidence in `..\_evidence\v024-integration-20261202\sweep\`):
- `sweep.log`: the local sweep stops at
  `tests/inner/test_claude_sdk_windows_static_helper_session.py::test_windows_static_key_gateway_completes_real_sdk_turns`.
  (`test_windows_key_file_has_a_protected_current_user_acl` also fails locally; check
  whether it fails at the v0.23 baseline before treating it as new.)
- `single.log` (from `run-single.ps1`): run alone, all four SDK turns succeed (the last
  lines are "Reply: WINDOWS_STATIC_HELPER_OK" and "Strict refreshed-key-only turn
  authenticated…"). After that, nothing more: no PASSED or FAILED line and no
  `single-exit.txt`. The runner was stopped by the previous session, so it is **not proven**
  whether the test hangs in cleanup or the interpreter crashed.
- The test's cleanup is `await executor.close()`, then `server.should_exit = True`,
  `worker.join(5)`, then assertions that the CLI process exited and the key-file directory
  was removed.
- The test file is identical in v0.23 and v0.24. `claude-agent-sdk` is pinned at 0.2.121 in
  both releases. `omnigent/inner/claude_sdk_executor.py` changed by 768 insertions and 341
  deletions between v0.23.0 and v0.24.0, so the executor's close path is the main suspect.
  The test runs the real Claude CLI installed on the machine (locally 2.1.332).

**Do this, in order, without stopping between steps:**
1. Rerun the single test in the background with a stack dump on hang:
   add `-o faulthandler_timeout=60` to the `run-single.ps1` command (keep `-X dev`), set
   `PYTHONMALLOC=debug` like CI, and write the exit code at the end. Record the PID. The
   dump shows where cleanup blocks; a missing dump plus a non-zero exit code means a crash.
2. Run the same test on the v0.23 code: `git worktree add ..\omnigent-wt-v023 5a14531b2`
   (record it, remove it afterwards), using the main checkout's `.venv` with
   `PYTHONPATH` pointing at the worktree. Confirm it passes there, on the same Claude CLI.
3. Diff the close and shutdown path:
   `git diff refs/upstream-release/v0.23.0 refs/upstream-release/v0.24.0 -- omnigent/inner/claude_sdk_executor.py`
   (look at `close`, client disconnect, process termination and the API-key-helper key
   file cleanup), together with the fork wrappers that touch it
   (`omnigent/_fork/windows_claude_bridge.py`, `omnigent/_fork/windows_launch.py` and their
   leaf modules; find them with the Grep tool on `claude_sdk_executor`).
4. Fix the cause in a registry wrapper or leaf module (seam order in the skill), with a test
   that fails before the fix. Do not skip, mark or weaken the test. If the cause is in
   upstream code that is wrong on every platform, also note it as an upstream candidate in
   [UPSTREAM.md](UPSTREAM.md).
5. Run the whole `tests/inner/test_claude_sdk_windows_*.py` group and
   `tests/test_fork_patch_guards.py` locally, then run the broader sweep locally in the
   background (`run-sweep.ps1`) and check it gets past this file.

### 2. Commit and push round 6

- Commit the fix, plus the doc changes that are already in the working tree:
  `UPSTREAM.md` (filed status), `upstream-prs/disabled-servers-lock-PR.md`, the round 5 row
  in the release record, and this handover.
- Push and dispatch Fork release validation and Lint:
  `gh workflow run fork-release-ci.yml -R MusicPartner/omnigent --ref windows-parity/v0.24-integration`
  and the Lint workflow. Verify each run's `headSha`. Add the round 6 row before pushing.
- If a step fails, read the raw log, fix and continue with the next round. Batch all known
  fixes into one push.

### 3. Final-SHA validation

When Fork and Lint are green on one SHA, dispatch Integration, E2E and Docker
(`publish=false`) on that SHA as one round. Record the run IDs and results in the release
record.

### 4. Hand over for human acceptance

Write the W-008 and W-009 steps (from `windows-lessons.md` "Human acceptance") with the
artifact links of the validated SHA into this file, then stop: acceptance is the
maintainer's.

### Background items (do while long runs are going, never instead of step 1)

- Upstream PRs, from fork branches `fix/command-text-helper` (its earlier `server-rest`
  failure was a runner cancellation) and `fix/disabled-servers-filelock` (closes W-055 when
  merged). Find them with `gh pr list -R omnigent-ai/omnigent --author "@me"` and read
  maintainer comments with `gh pr view <number> -R omnigent-ai/omnigent --comments`. Answer
  only factual questions, and report anything needing a decision.
- Remaining v0.24 Windows gaps: W-082 (model-access launches use the tmux builder; needs a
  design) and W-095 (new shell-text call sites; waits on the command-text helper).

## Permissions

Allowed (maintainer, 2026-12-02 and 2026-12-03): local commits on
`windows-parity/v0.24-integration`; pushes to that branch and manual dispatches of the fork
workflows within the round budget; Integration, E2E and Docker with `publish=false`.

Not allowed: a PR or any change to `main`; WSL; force-push or history rewrite;
`--no-verify` on fork commits (it was allowed once, only for the upstream PR commits);
publishing Docker images; ending processes you did not start; new comments or PRs upstream
without asking.

## Working rules

- Keep upstream lines byte-identical; new Windows behaviour goes into `omnigent/_fork/` (a
  registry `Patch`) or a leaf module. Test-only platform marks go in
  `tests/_fork_platform_markers.py`, not in upstream test files.
- Never weaken tests, add blanket skips or reduce security to get CI green.
- `release-test-groups.json` and the pinned steps in `fork-release-ci.yml` are frozen
  against fixtures. New fork test files go only into the fork-owned lists (next to
  `test_native_resume_hint_windows.py`) and into `scripts/windows_safe_pytest.ps1`.
- Single checkout `D:\Develop\Source\OpenSource\_AI\Omnigent\omnigent`. Scratch and evidence
  go to `..\_evidence\v024-integration-20261202\`.
- Sub-agents: Haiku for bulk work, Sonnet for complex work. Verify their diffs yourself.
- Search with the Grep and Glob tools. For `rg` in a terminal, the session PATH can be
  stale; prefix only that command with
  `$env:Path = [Environment]::GetEnvironmentVariable("Path","Machine") + ";" + [Environment]::GetEnvironmentVariable("Path","User") + ";" + $env:Path`.
- New docs carry no PR or issue numbers.

## Environment notes

- Commit env (PowerShell): `$env:PYTHONUTF8='1'; $env:UV_NO_SYNC='1'`, then loop `git add`
  and `git commit -s` up to 3 times; the line-ending hook fails the first attempt by design.
  The reference-policy hook rejects some product and tool names in new text, including
  test file names; use generic names.
- Local pytest: one process per test file with its own `--basetemp` under the evidence
  folder; use `.\.venv\Scripts\python.exe`.
- Linux-flag emulation for marker checks: `-p linux_flags` with `PYTHONPATH` pointing at
  `..\_evidence\central-patches-20261202\plug`.
- Platform-marker audit: `audit-platform-markers.py --baseline-sha 0814a5599d516862ab6e1bfd5e5c09a31f76c559`.
- Upstream's own hooks need `.venv/bin/python` and do not run on native Windows.

## Open risks

- Round 5 sweep failure (step 1): a Claude SDK session on Windows may not close cleanly in
  v0.24. This is a product issue, not only a test issue.
- W-082: Claude model-access launches need a Windows design (they need a sandbox).
- W-055: disabling MCP servers does not persist on Windows until the upstream locking PR
  lands; the strict MCP test is marked `posix_only` in the registry meanwhile.
- Local only: `test_stale_liveness_cleanup_preserves_real_replacement` fails at the baseline
  too.
