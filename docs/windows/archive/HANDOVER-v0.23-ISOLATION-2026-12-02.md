# Archived handover: Windows fork, v0.23 integration and isolation (2026-12-02)

Opening prompt for the next session. The session-1 handover is archived in
[archive/HANDOVER-v0.23-INTEGRATION-2026-12-01.md](HANDOVER-v0.23-INTEGRATION-2026-12-01.md).

First actions:
1. Read `AGENTS.md`, then `.claude/skills/omnigent-release-integration/SKILL.md` and
   `references/windows-lessons.md`.
2. Verify state: `git branch --show-current` is `windows-parity/v0.23-integration`,
   `git rev-parse HEAD` is `50a9a3f7b` or later, and `git status --short`.
3. Rounds 17 and 18 are green on `50a9a3f7b` (fork, Lint, Integration, E2E, Docker); start
   from the human acceptance step or the next isolation target.
4. Continue at "Next steps" below.

## State

| Item | Value |
| --- | --- |
| Branch | `windows-parity/v0.23-integration`, HEAD `50a9a3f7b` |
| Merge commit | `0086c554b` (parents `06b3c4e2d` isolation tip, `033963227a3b` upstream v0.23.0) |
| Upstream refs | `refs/upstream-release/v0.23.0` = `033963227a3b54803ae00c5ef0f0f6fe97f5549d`; upstream dev main = `origin/main` `2691976ca` for trial merges |
| Remotes | `origin` (the fork) only; upstream tags live in `refs/upstream-release/*` |
| Committed | Central patch registry (`54d98273f` to `50a9a3f7b`, see the release record), Batch B, isolation round 2 (`1d191379f` to `524ee65d5`), review fixes `b49c3e288` |
| Docs | Registry docs (roadmap, skill, lessons, release record, this handover, open work) are a docs-only change on top of `50a9a3f7b`; no CI needed |

Records: [RELEASE-INTEGRATION-0.23.md](../RELEASE-INTEGRATION-0.23.md) (merge, CI rounds,
Batch B, isolation round 2), [OPEN-WORK.md](../OPEN-WORK.md) (every open item, W-IDs),
[SUPPORT-LIMITS.md](../SUPPORT-LIMITS.md), [UPSTREAM.md](../UPSTREAM.md).

## CI rounds and budget

| Round | SHA | Runs | Result |
| --- | --- | --- | --- |
| 8 | `4de5a24df` | lint, integration, e2e, docker | green (one E2E shard flaky, green on rerun) |
| 9 | `597d11dae` | fork 46738720042, lint 46738726312 | fixed in later commits |
| 10 | `7341a46bd` | fork 46742985248, lint 46742992168 | all green |
| 11 | `524ee65d5` | fork 46864481430, lint 46864488199 | contract jobs failed (fork mux test patch targets), fixed `24fcc8c0c` |
| 12 | `24fcc8c0c` | fork 46868770938, lint 46868777481 | focused Linux: two `.cmd` launcher tests marked `windows_only`, `810b2780d` |
| 13 | `810b2780d` | fork 46874382007, lint 46874389071 | all green |
| 14 | `810b2780d` | integration 46880585027, e2e 46880591482, docker 46880597947 | green (E2E shard 4 rerun once) |
| 15 | `dcf635f49` | fork 46896398846, lint 46896406427 | all green (registry wave 1) |
| 16 | `fd1182e7f` | fork 46933990273, lint 46933992467 | lint, contracts, native Windows green; focused Linux content search test failed, fixed `50a9a3f7b` |
| 17 | `50a9a3f7b` | fork 46938690107, lint 46938700760 | all green |
| 18 | `50a9a3f7b` | integration 46946267737, e2e 46946274886, docker 46946282859 | all green, first attempt |

Budget: 25 rounds in total (raised 2026-12-02), 18 used, 7 remaining. `50a9a3f7b` is the validated checkpoint (all workflows green); its artifacts are the human-acceptance target (release record, "Final-SHA validation (`50a9a3f7b`)").
The earlier checkpoint `810b2780d` (round 14) stays recorded as the pre-registry baseline.

## Measurements (base `refs/upstream-release/v0.23.0`)

- Fork edits (diff hunks) in upstream-owned `omnigent/` files: 328 at the merge, 342 at
  `7341a46bd`, 266 at `524ee65d5`, 149 at `50a9a3f7b` (-55% against the merge), in 46 files
  (28 files have one or two edits).
- Largest remaining: `claude_native/bridge.py` 21, `inner/os_env.py` 9, `native_cost_popup.py` 7,
  `cli.py` 7, `codex_executor.py` 6, `kimi_native/credentials.py` 6.
- Fork edits in upstream test files: 768 at the merge, 742 now (unchanged by the registry).
- Trial merge against upstream dev main: 24 conflicting files at `7341a46bd`, 16 at `524ee65d5`,
  15 at `50a9a3f7b`. The only `omnigent/` file left is `omnigent/version.py`.
- Registry: 49 patches, 36 of them unguarded (injected names and module proxies).
- Local checks on the `524ee65d5` tree: ruff clean, pyrefly 0 errors, contracts audit ok,
  platform-marker audit ok (needs the full 40-character baseline SHA), new seam tests
  224 passed and 1 skipped.

## Next steps (in order)

1. **Done 2026-12-02:** rounds 11-13 fixed and green; round 14 validated `810b2780d` with
   Integration, E2E and Docker (see the release record, "Final-SHA validation").
2. **Done 2026-12-02: central patch registry landed** (`54d98273f` to `50a9a3f7b`). Fork
   wrappers live in `omnigent/_fork/`, applied by a post-import hook from one line in
   `omnigent/__init__.py`; `tests/test_fork_patch_guards.py` fails CI when upstream changes a
   wrapped function. Mechanism and rules: [roadmap](../WINDOWS-ISOLATION-ROADMAP.md), section
   "Central patch registry". Upstream-file fork edits went from 266 to 149 (design target was
   about 50-70). Follow-ups: W-089 (property support), W-090 (`python -m` modules other than
   `cli.py`), W-091 (36 unguarded patches), W-092 (mid-body edits as upstream candidates),
   W-093 (acceptance build: `50a9a3f7b`, done). Upstream contributions: not now.
3. **Human acceptance on a real Windows machine** (W-008, W-009): install or launch the
   artifacts; Claude and Codex native sessions; two-pane short, multiline and 20 KB paste;
   Stop then a follow-up; file-edit original content; hooks fire; desktop Quit leaves an
   independent CLI alive. Steps are in `windows-lessons.md` "Human acceptance".
4. **Final records.** Release record validation, artifact and human tables; README and
   roadmap status; skill lessons; repo memory file.
5. **Next isolation targets**, in this order (measure each with the dry merge, one commit per item):
   1. Test-file fork edits first (W-087, 742 hunks in 124 files, 75 % in 36 files). Use
      fork-owned portability fixtures (`tests/_fork_fixtures.py`: short socket paths, LF writer,
      absolute-dir helper, Linux `os` emulation) and move Windows-only cases to `*_windows.py`
      siblings. Test-edit policy: no Windows branches in upstream test bodies. New cases go to
      sibling files and skips to the marker registry (bulk work, cheap model).
   2. Registry property support (W-089). Two harness properties still carry fork edits.
   3. Remaining mid-body edits as upstream candidates (W-092): `bridge.py` 21, `os_env.py` 9,
      kimi credentials, qwen. Do this only when the maintainer reopens contributions.
   Then, unchanged from the earlier plan:
   - A fork backend fixture for `test_terminal.py` and `test_launch_failure_cleanup.py`,
     keeping the pinned contract node ids (design work).
   - Seam contract tests for every registry wrapper, so upstream changes fail loudly (W-078,
     W-091).
   - v0.24 rehearsal: rerun the trial merge after each upstream sync; pre-resolve
     `content_search.py` (W-083), `chatStore.test.ts` (W-084) and `model_access` (W-082).
   - Upstream candidates (only when the maintainer approves contributions): pure test
     portability fixes, `O_NONBLOCK`, pane reaper, `os_env` `launch_command` (W-086).
   - Web: framing test for `forkSessionReady.ts`, then drop unused code (W-085).
   Proposed gate for v0.24: at most 8 conflicting files excluding version files, and no
   source file needing semantic rework.
6. **v0.24 preparation.** Use the conflict list below (15 files at `50a9a3f7b`; the list was
   taken at `524ee65d5` and must be regenerated at the merge). Version and lock files take
   upstream, then reapply real Windows pins and regenerate the lock. Resolve W-082
   (`model_access`), W-083 and W-084 at the merge.

Trial-merge conflicts against upstream dev main at `524ee65d5` (16; `50a9a3f7b` has 15): `integrations/slack/pyproject.toml`,
`omnigent/version.py`, `pyproject.toml`, `sdks/python-client/pyproject.toml`,
`sdks/ui/pyproject.toml`, `uv.lock`, `omnigent/runner/content_search.py`,
`tests/e2e_ui/conftest.py`, `tests/inner/test_claude_sdk_executor.py`,
`tests/inner/test_codex_worker_containment.py`, `tests/inner/test_model_auth.py`,
`tests/inner/test_sandbox.py`, `tests/inner/test_terminal.py`,
`tests/runtime/harnesses/test_executor_adapter.py`,
`tests/terminals/test_launch_failure_cleanup.py`, `web/src/store/chatStore.test.ts`.

## Decisions taken 2026-12-02

- Fork wrappers are applied from one central package (`omnigent/_fork/`) with guard tests.
  Upstream contributions are not now. Target was about 50-70 upstream-file fork edits; 149 now.
- Push triggers are removed from `fork-release-ci.yml` (it keeps `pull_request` and
  `workflow_dispatch`); W-073 is resolved. Upstream workflow files on main are not edited.
  Correction: the 2026-12-01 sync of main started no runs; the 2026-10-30 and 2026-10-31
  syncs did.
- TCP runner auth (W-045) is not needed now. Reopen if anything sets
  `OMNIGENT_RUNNER_TCP_BASE_URL`.
- The Windows first-class support ADR is accepted for the fork.
- `..\omnigent-wt-baseline`: its contents were deleted. The empty folder is held open by a
  running `omnigent server --port 50410` started from that folder's venv. It was not
  started by the agent and is left running; do not stop it.

## Open risks

Full list with status is in [OPEN-WORK.md](../OPEN-WORK.md) (W-074 to W-093). Registry follow-ups
W-089 to W-093 are new.

- W-074 Codex hook argv rebuilt in leaves; W-075 `_MUX_AWARE_HARNESSES` relies on the psmux
  tmux alias; W-076 runner locator wiring untested; W-077 readiness cache key and reason
  text; W-078 whole-body replacements; W-079 `IS_WINDOWS` read from several modules;
  W-080 `setattr` sandbox override; W-081 route-hook re-quoting.
- W-082 `model_access` on upstream terminal launches goes to the wrong builder on Windows.
- W-083 `content_search.py`, W-084 `chatStore.test.ts` (both conflict at the next merge).
- W-085 `tapStreamReady` has no test of its own; W-086 `os_env.py` upstream candidate.
- W-087 test-file fork edits are the largest merge cost; W-088 local Windows test hangs.
- Not tracked as a risk: review finding F8 (direct-attach resolver is `None` in local
  mode), an edge case.

## Working rules

- Manual dispatch only (`gh workflow run <file> -R MusicPartner/omnigent --ref windows-parity/v0.23-integration`),
  only the affected workflows, within the round budget. No push or schedule triggers.
- No PR and no change to `main`. No WSL. No force-push or history rewrite. No `--no-verify`.
  Do not end processes you did not start; never run `kill-server -a`.
- Single checkout `D:\Develop\Source\OpenSource\_AI\Omnigent\omnigent`. Scratch and
  evidence go to `..\_evidence\<topic>-<date>\`. A temporary baseline worktree is allowed
  only for a simultaneous baseline run; remove it, and `cmd /c rmdir` its `.venv` junction first.
- Commit only when no agent is editing (pre-commit also runs on untracked files). A failed
  commit leaves files staged: check that the index is empty before the next commit.
- Give each delegated agent disjoint file ownership. Verify sub-agent diffs yourself.
  Bulk work: Haiku; complex work: Sonnet.
- Keep upstream lines byte-identical. New Windows behaviour goes into a registry wrapper in
  `omnigent/_fork/` (the seam order is in the skill). Module-end rebinding and append-only
  overrides are superseded.
  Check each touched upstream file with a 3-way `git merge-file` (base: tag, theirs:
  `origin/main`) and the whole tree with `git merge-tree --write-tree`.
- Never weaken security, drop working behavior, hide coupling to reduce counts, or change
  Linux and macOS behavior. Small, reversible commits with fail-before tests.
- `AGENTS.md`: no browser verification unless asked; short scenario comments; generic names
  and reserved example domains in all new text; no PR or issue numbers in new docs.

## Environment notes

- Hook and commit env (PowerShell):
  `$env:PYTHONUTF8='1'; $env:UV_NO_SYNC='1'; $env:PATH="$env:APPDATA\Python\Python313\Scripts;C:\Program Files\Git\bin;$PWD\.venv\Scripts;C:\Program Files\nodejs\node_modules\corepack\shims;$env:PATH"; $ErrorActionPreference='Continue'`
  Then loop `git add` and `git commit -s` up to 3 times (the line-ending hook fails the
  first attempt by design).
- uv 0.13.4 or later: `$env:APPDATA\Python\Python313\Scripts\uv.exe`.
- Local pytest: `.\.venv\Scripts\python.exe -m pytest <nodes> -n 0 --reruns 0 -p no:cacheprovider -q`.
  Remove stray `C*pytest-of-*` folders at the repo root afterwards.
- Platform-marker audit: `.github/scripts/ci/audit-platform-markers.py --baseline-sha 033963227a3b54803ae00c5ef0f0f6fe97f5549d`.
- CI does not set `PYTHONUTF8`; reproduce encoding issues with it unset.
- `git status` may show LF/CRLF-only `M` entries; use `git diff --ignore-cr-at-eol --name-only`.
- Terminal output compression can hide diff lines; write long output to a file and read it.
- psmux probes: private `PSMUX_DATA_DIR`, `PSMUX_NO_WARM=1`, own `-S` path, kill only that path.
- Local limits (not CI): no symlink privilege (WinError 1314); `printf` needs Git `usr\bin` on PATH.
- Evidence outside the repo: `..\_evidence\round11-20261202\FACTS.md`,
  `..\_evidence\isolation-20261202\REVIEW-1-FINDINGS.md`, `..\_evidence\prd-review-20261201\`,
  `..\_evidence\batch-b-20261201\b8\` (test-file inventory).
