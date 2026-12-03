# Current handover: Windows fork, v0.24 integration (2026-12-03)

Opening prompt for the next session. The v0.23 handovers are archived in
[archive/HANDOVER-v0.23-ISOLATION-2026-12-02.md](archive/HANDOVER-v0.23-ISOLATION-2026-12-02.md)
and [archive/HANDOVER-v0.23-INTEGRATION-2026-12-01.md](archive/HANDOVER-v0.23-INTEGRATION-2026-12-01.md).

First actions:
1. Read `AGENTS.md`, then `.claude/skills/omnigent-release-integration/SKILL.md` and
   `references/windows-lessons.md`.
2. Verify state: `git branch --show-current` is `windows-parity/v0.24-integration`,
   `git rev-parse HEAD` is `c843c2585` or later, and `git status --short`.
3. Read the round table in [RELEASE-INTEGRATION-0.24.md](RELEASE-INTEGRATION-0.24.md) and
   continue at "Next steps" below.

## State

| Item | Value |
| --- | --- |
| Branch | `windows-parity/v0.24-integration`, HEAD `c843c2585` |
| Merge commit | `c7d89f736` (parents `5a14531b2`, the v0.23 branch tip, and `0814a5599`, upstream v0.24.0) |
| Upstream refs | `refs/upstream-release/v0.24.0` = `0814a5599d516862ab6e1bfd5e5c09a31f76c559`; v0.23.0 = `033963227a3b54803ae00c5ef0f0f6fe97f5549d` |
| Remotes | `origin` (the fork) only; upstream tags live in `refs/upstream-release/*` |
| Earlier checkpoint | `windows-parity/v0.23-integration` at `5a14531b2` (`50a9a3f7b` is the validated v0.23 build) |
| Upstream proposal | The command-text helper issue and pull request in the upstream repository, opened from branch `fix/command-text-helper` on the fork. Spec and fork impact: [upstream-prs/command-text-PR.md](upstream-prs/command-text-PR.md) |

Records: [RELEASE-INTEGRATION-0.24.md](RELEASE-INTEGRATION-0.24.md) (merge, rounds, audits),
[OPEN-WORK.md](OPEN-WORK.md) (W-IDs; W-094 to W-096 are new with v0.24),
[SUPPORT-LIMITS.md](SUPPORT-LIMITS.md), [UPSTREAM.md](UPSTREAM.md).

## CI rounds and budget

Budget: 10 rounds for this release (set 2026-12-02); a round is a push plus its manual
dispatches. Details and outcomes are in the release record.

| Round | SHA | Runs | Result |
| --- | --- | --- | --- |
| 1 | `c7d89f736` | fork 46977386921, lint 46977394995 | two fork contract tests failed; fixed `c0e65ab61` |
| 2 | `c0e65ab61` | fork 46980322603, lint 46980328843 | one content-search transport test failed (moved `_SEARCH_SCRIPT`); fixed `c843c2585` |
| 3 | `c843c2585` | fork 47076790760, lint 47076796464 | Lint green; native Windows failed one new POSIX-only v0.24 test (W-055); marked `posix_only` |
| 4 | `44e053051` + docs | pending | W-094, W-089, W-096 fixes and W-087 test moves |

## Measurements (base `refs/upstream-release/v0.24.0`, HEAD `c843c2585`)

- The merge had 15 conflicting files, none in `omnigent/` source: version and lock files, and
  fork-edited upstream tests.
- Fork edits (diff hunks) in upstream-owned `omnigent/` files: 150 in 46 files (149 before the
  merge). Largest: `claude_native/bridge.py` 21, `inner/os_env.py` 10, `native_cost_popup.py` 7,
  `cli.py` 7, `codex_executor.py` 6, `kimi_native/credentials.py` 6.
- Fork edits in upstream test and web files: 776 hunks in 141 files (W-087).
- Delta audit (base v0.23.0, fork `5a14531b2`, target v0.24.0): 485 fork paths, 96 path
  overlaps with upstream changes (a review signal, not conflicts).
- Local checks on `c843c2585`: patch guards and release tooling 234 passed; platform-marker
  audit and contracts audit clean.

## Next steps (in order)

1. **Round 3 result.** If green, dispatch Integration, E2E and Docker (`publish=false`) on the
   same SHA as one round, and record the final-SHA validation in the release record. If not,
   fix within the budget.
2. **Human acceptance** on the validated v0.24 artifacts (W-008, W-009). Steps are in
   `windows-lessons.md` "Human acceptance".
3. **Remaining v0.24 Windows gaps:** W-082 (model-access terminal launches use the tmux builder)
   and W-095 (new shell-text call sites; waits on the upstream command-text helper). W-094 is fixed.
4. **Upstream proposal:** watch the command-text issue and pull request for maintainer replies. The
   "Maintainer Approval" check fails until a maintainer acts. If the change lands upstream,
   follow the removal plan in
   [upstream-prs/command-text-integration-impact.md](upstream-prs/command-text-integration-impact.md).
5. **Isolation** (unchanged order): test-file fork edits (W-087), registry property support
   (W-089), mid-body edits as upstream candidates (W-092).

## Open risks

- W-082: Claude model-access launches need a Windows design (they need a sandbox).
- W-055: disabling MCP servers does not persist on Windows (`set_disabled` uses fcntl only).
- Local only: `test_stale_liveness_cleanup_preserves_real_replacement` fails at the baseline too.

## Working rules

- Manual dispatch only (`gh workflow run <file> -R MusicPartner/omnigent --ref windows-parity/v0.24-integration`),
  only the affected workflows, within the round budget.
- No PR and no change to `main`. No WSL. No force-push or history rewrite. No `--no-verify`
  on fork commits. Do not end processes you did not start.
- Single checkout `D:\Develop\Source\OpenSource\_AI\Omnigent\omnigent`. Scratch and evidence go
  to `..\_evidence\<topic>-<date>\` (this release: `..\_evidence\v024-integration-20261202\`).
- A merge commit that brings in upstream text can fail the reference-policy hook on upstream's
  own words. Check the fork-added text with `dev/lint/lint_reference_policy.py --base MERGE_HEAD
  --head <candidate>`; the maintainer then commits with `SKIP=reference-policy` for that commit only.
- Verify sub-agent diffs yourself. Bulk work: Haiku; complex work: Sonnet.
- Keep upstream lines byte-identical; new Windows behaviour goes into `omnigent/_fork/`.

## Environment notes

- Hook and commit env (PowerShell): `$env:PYTHONUTF8='1'; $env:UV_NO_SYNC='1'`, then loop
  `git add` and `git commit -s` up to 3 times. Without `PYTHONUTF8` the custom-lint hook fails
  with `UnicodeDecodeError`.
- New web dependencies after an upstream merge: run `pnpm install --frozen-lockfile` in `web/`
  before committing, or the web type-check hook fails.
- `uv.lock`: regenerate with the CI-pinned uv, `uvx --from "uv==0.13.4" uv lock`.
- The pre-push line-ending hook can fail once after rewriting working-tree CRLF to LF; the
  retry passes. `git status` may then list many stat-only `M` entries;
  `git diff --shortstat` shows whether any content changed.
- Local pytest: one process per test file with its own `--basetemp` under the evidence folder.
- Platform-marker audit: `audit-platform-markers.py --baseline-sha 0814a5599d516862ab6e1bfd5e5c09a31f76c559`.
- Upstream's own hooks need `.venv/bin/python` and do not run on native Windows; the upstream
  pull request was checked by hand (ruff, format, pyrefly, reference policy, test-quality lints).
- The upstream proposal worktree is `..\_evidence\upstream-pr-20261202\wt` (branch
  `fix/command-text-helper`, pushed). Remove it with `git worktree remove` once the pull
  request needs no local changes.
