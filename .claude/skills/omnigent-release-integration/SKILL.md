---
name: omnigent-release-integration
description: "Use when planning, implementing or resuming an upstream Omnigent stable-release integration into the Windows fork, updating its handover, or planning or measuring Windows isolation. Covers isolation-first conflict reduction, historical contracts, merge versus replay, semantic ledgers, economical delegation and baseline-relative validation; not new harnesses or ordinary package publishing."
---

# Omnigent release integration

Carry the latest validated Windows behavior onto an explicit stable upstream
release with a reviewable delta. Use Plan, Implement, Validate phases only as
authorized. Plan-only stops before branch construction or runtime edits.
Historical permissions and transcripts are evidence, not new authorization.
Save planning documents only when requested or required by the current workflow.

## Establish source, target and permissions

1. Read the chosen checkout's `AGENTS.md`, scoped guidance and
   `.github/FORK_MAINTENANCE.md`. Record repository, branch, full HEAD, dirty
   paths, worktrees and remotes. Preserve foreign edits, installations and live
   sessions. A checkout can lag the selected source at any release; verify its
   branch and HEAD rather than trusting the folder name.
2. Use [sources.md](./references/sources.md) for targeted handover recovery.
   Distinguish full transcripts, recovered prompts and summaries. Prefer latest
   user corrections, actual code and raw results. Report missing history.
3. Resolve the exact upstream stable tag and full SHA. If asked for latest,
   resolve it now. Record fork source, previous upstream release and actual Git
   merge base (`git merge-base HEAD <target>`) separately; they can differ.
   Upstream tags sit on release-bump commits that later tags do not contain, so
   the v0.23 merge base was the commit just before the v0.20 version bump; lock,
   version and `pyproject` files conflict even without fork edits.
   `origin/main` is the fork; upstream main can be newer than the stable
   release. Do not accidentally integrate development main. Upstream is not a
   configured remote; fetch tags into `refs/upstream-release/*`.
4. Record scope, accepted differences, retry/cost rules and separate permission
   for local implementation, commits, pushes, Actions and publishing in the
   [integration record](./assets/integration-record.md).

## Analyze the upstream release before merging

Find the Windows gaps a release brings before the first CI round, not through it. In v0.24
every Windows problem surfaced only in CI rounds 5 and 6. The static scan below would have
flagged 9 of 11 of them; the other 2 needed a native Windows run of the changed tests.

1. **Scan the delta.** Run `scripts/upstream-delta-scan.py --previous <old tag> --target
   <new tag> --fork <pre-merge fork tip> --out <evidence>/upstream-delta.md`. It lists new
   modules, test growth, platform-sensitive additions by category (POSIX file system, links,
   processes and signals, lifecycle and close paths, shell and paths, terminals, sandbox,
   platform checks), modules whose registry patches upstream changed, fork-edited files that
   upstream also changed, dependency and workflow changes. Read the release notes too.
2. **Build the Windows impact ledger** (template in the [integration record](./assets/integration-record.md)):
   one row per new feature or module, and per flagged area. Every row gets exactly one
   disposition: works as is; needs a Windows transport (registry wrapper or leaf); upstream
   refuses on Windows (support limit); POSIX-only test (marker registry entry with a reason);
   unknown. Delegate the first pass to a low-cost model, grouped by module; the coordinator
   verifies every disposition other than "works as is" against the code.
3. **Check behaviour, not only fingerprints.** For modules with registry patches or fork
   seams, read upstream's changed callers and lifecycle (close, shutdown, task ownership).
   v0.24 moved Claude `close()` into a new task, which sent a live CLI into the fork's
   Windows termination path.
4. **Run the new and changed tests on native Windows early**, on a temporary worktree of the
   target tag and again on the merged tree, before the first CI round. Prepare the host first:
   Developer Mode on (symlink tests), Git's `usr\bin` first on PATH so `bash`/`sh` are Git's
   and never the WSL launcher. Resolve every "unknown" row from these results.
5. **Budget CI time.** Scale the last green Windows sweep duration by the test growth and
   compare it with each job's `timeout-minutes`; change a limit through the workflow policy
   test, never by loosening it.
6. **Gate.** Merge only with a complete ledger, and dispatch the first CI round only after
   step 4. Record new support limits and open items as you go.

Keep integration points few: prefer a support limit or marker with a reason over new code
when upstream itself refuses a feature on Windows, and prefer one registry wrapper over
several edits. Record the footprint per release (fork-edited upstream files, registry
patches, marker entries); it should not grow without a reason in the record.

The v0.19, v0.20 and v0.23 integrations used dedicated
`windows-parity/v0.<N>-integration` branches, not promotion to main. Preserve
the no-PR-to-main and no-WSL boundaries, and keep main's manual-only automation
policy unless explicitly changed. Do not backport
generic proposals as established behavior or reuse one-off permissions.

## Workspace, branches and cleanup

Work in the single consolidated checkout
(`<workspace>\omnigent`, where `<workspace>` is the maintainer's local folder that also holds
`_evidence`, `_scripts` and `_artifacts`). The fork is public: keep real local paths, internal
host names, keys, the installer and its URLs out of the repository. Switch branches in place
with `git switch`; do not create a second folder, clone or worktree by default.

- **Before switching:** `git status --short` must be clean. Commit finished work,
  or `git stash push -u -m "<topic>"` unrelated edits and record the stash name.
  Never discard foreign or unexplained edits; back them up under `_evidence\`.
- **Create the integration branch in place:**
  `git switch -c windows-parity/v0.<N>-integration <isolation-tip>`, then
  `git merge --no-ff <target-sha>`. Resolve, test and commit in the same folder.
  An interrupted merge is resumed or aborted (`git merge --abort`) in place,
  never abandoned for a new folder.
- **Read-only comparisons need no checkout:** use `git show <ref>:<path>`,
  `git diff <a> <b> -- <path>`, `git merge-tree --write-tree` and the bundled
  dry-merge scripts instead of checking out another version.
- **A worktree is justified only** when two refs must run at the same time (for
  example baseline-versus-candidate tests that cannot run sequentially), or a
  long run must continue while the main checkout changes branch. Place it at
  `..\omnigent-wt-<topic>`, record its path and purpose in the integration
  record, and do not install packages globally from it.
- **Scratch files** (scripts, dumps, reports) go under `..\_evidence\<topic>-<date>\`,
  never in the repository tree. A sub-agent's leftover file in the repo root is
  moved there before committing.

Clean up at each milestone (merge committed, branch pushed, or work abandoned):

1. `git worktree list`: for each worktree you created, verify it has no
   uncommitted or unpushed work, then `git worktree remove <path>` and
   `git worktree prune`. Back up any unique files first.
2. `git branch -vv`: delete local branches whose work is merged or pushed
   (`git branch -d`; use `-D` only after confirming the commits exist on a
   remote ref or in a recorded backup). Keep the current integration branch.
   Do not delete remote branches without permission.
3. `git stash list`: restore or drop stashes you created; report any others.
4. Remove stray test output from the repo root (for example `C…pytest-of-…`
   folders) and confirm `git status --short` shows only intended changes.
5. Record the final branch, worktree and stash state in the handover.

## Isolate before integrating

Reduce the dry-merge conflict surface on the isolation branch first, then
create `windows-parity/v0.<N>-integration` in the same checkout and merge the
upstream tag with history preserved.

Measure with the bundled [scripts](./scripts/README.md): `measure-conflicts.ps1`
(conflicted files), `show-conflict-hunks.ps1` (blocks per file) and
`isolation-footprint.ps1` (fork footprint plus fork-modified files that upstream
also changed but that merge cleanly). v0.23 dropped from 70 to 34 conflicted
files after the isolation steps and to 32 after merge fixes
([RELEASE-INTEGRATION-0.23.md](../../../docs/windows/RELEASE-INTEGRATION-0.23.md)); 120 further files merged cleanly yet overlapped upstream changes.

Stop isolating when the remaining conflicts are version/lock files, shared
policy kept upstream-shaped, or fork-edited upstream tests whose edits are not
Windows-specific. Then check every fork override against the target before
merging: wrappers must forward new keyword arguments (`**kwargs`), and
`if IS_WINDOWS:` blocks must not reference names the target removed. Prefer one
post-processing pass over a finished upstream structure (for example hook
settings) to per-item overrides that break whenever upstream adds an item.

Seam preference, Windows-only fork code, and test placement rules are in
[Windows lessons](./references/windows-lessons.md#isolation-seams).

Isolation seam order (since 2026-12-02; the current counts are in the
[roadmap](../../../docs/windows/WINDOWS-ISOLATION-ROADMAP.md#central-patch-registry-current-isolation-mechanism-2026-12-02)):

1. Registry wrapper in `omnigent/_fork/`: a patch that wraps a whole upstream function,
   class or method. It is applied after import and passes through off Windows.
2. One call into a leaf module for a branch in the middle of an upstream body.
3. Generic portability fix (a change that is correct on every platform), which is an
   upstream candidate.

Module-end rebinding and append-only `if IS_WINDOWS:` overrides are superseded by step 1.

## Choose a strategy once

Use the latest validated Windows integration as the next source, verified by
branch and HEAD. Record the strategy before creating the integration branch,
following [Workspace, branches and cleanup](#workspace-branches-and-cleanup):

- **History-preserving merge:** branch from the Windows source and merge the
  exact stable SHA. Prefer when ancestry is useful and obsolete policy can be
  reconciled safely. v0.17-to-v0.19 retained both source histories this way.
- **Semantic replay:** branch from the stable SHA and port behavior in attributed
  topic commits when that makes a reorganized delta more reviewable.

Both require a recoverable source ref and semantic ledger. Neither permits
rewriting published history, moving an existing backup, promoting main or
repeatedly changing branch basis without new evidence and a recorded reason.

## Inventory behavior, not only conflicts

Compare the cumulative fork diff from its previous upstream release, including
mixed commits and merge resolutions. Commit subjects and `git cherry` do not
prove semantic coverage. Check stable target code first, then upstream main,
merged fixes and relevant issues; label proposals as proposals.

Use one row per changed file:

`topic, old_path, target_path, behavior, disposition, upstream_evidence,
dependencies, owner, verification, result_commit, status, explanation`

Dispositions: `REPLAY`, `RECONCILE`, `DROP-UPSTREAM-COVERS`, `DROP-OBSOLETE`,
`REVIEW`. Every drop/deferral needs preserved behavior/tests and an explanation.
Recompute the prior ledger against the new target. Include general fixes,
test portability and release infrastructure, not only `IS_WINDOWS` files.
Keep review/live-acceptance gaps explicit even after automated checks pass.

Start with the current maintenance topic map; retarget moved callers/tests.
Keep stable release versions, lockstep SDK pins and locks unless an actual
dependency change requires regeneration. Inspect dependency groups instead
of copying obsolete `uv sync --extra dev` commands.

For new isolation, map historical contracts to current owners, tests and
support limits; verify each checkout's HEAD, since any copy can lag. Do not restore
obsolete code or old patch targets. The
[isolation roadmap](../../../docs/windows/WINDOWS-ISOLATION-ROADMAP.md) is the maintained
source for staged work; planning does not authorize runtime refactors.

## Delegate bounded work economically

Use the user's current explicit model selection, not historical price or
availability claims. Users name models as `provider:model` (for example
`github-copilot:claude-haiku-5.5`); the sub-agent tool accepts only exact
catalog display names such as `Claude Haiku 5.5 (copilot)`, so map the request
and confirm the name from the tool's error list. Never substitute a provider
silently. Bulk inventories, mechanical edits, docs and test triage go to the
cheap model; refactors across shared owners, reviews and reconciliation go to
the stronger model. The coordinator plans, delegates and verifies actual diffs,
because sub-agents can crash silently or return nothing while leaving partial
edits. Read-only Explore agents have no terminal, so give them exported files.

| Work | Allocation |
| --- | --- |
| Inventories, log triage, mechanical tests and bounded ordinary implementation | Lower-cost recent model when available and authorized |
| Ambiguous API/ownership decisions and final reconciliation | Coordinator; escalate only the difficult slice |

Delegate only independent substantial scopes with disjoint file ownership.
Supply immutable refs, owned paths, acceptance and task-specific attempt limits.
Workers report actual cwd/repository, branch, full HEAD, resolvable input refs
and absolute evidence directory before editing. A cwd in a prompt is not proof.
Stop on mismatch; never guess ref abbreviations or write relative `sessionfiles/`
into a checkout. Bound report output; policy-denied reports are not evidence.

Verify actual diffs/tracebacks rather than trusting a worker summary or a green
exit code from an unrelated command. Review one failed approach before repeating
it. Do not replace an active worker just to alter model selection unless asked.
If explicit model selection is unavailable, disclose that; never claim it was
used or change global settings. Batch independent reads and serialize shared
terminal/index operations and resource-heavy checks.

## Reconcile with narrow platform seams

Read [Windows lessons](./references/windows-lessons.md) for touched launch,
terminal, lifecycle, attachment and installer surfaces. Keep Windows mechanics
in leaf modules with thin callers. Preserve upstream APIs, settings/lifecycle
policy, credential refusals and POSIX behavior. Windows adapters transport
canonical policy rather than duplicating it.

Resolve conflicts by class: version/lock/`pyproject` take upstream, then
reapply only real Windows pins and regenerate the lock; fork-edited upstream
tests take upstream and re-add fork assertions in sibling files where possible;
shared-policy code takes upstream and re-adds Windows through the seam order above.
Do not add wrappers or rebinding to upstream files. Before committing an isolation edit,
run a 3-way `git merge-file` (base: release tag; theirs: upstream main) on each touched
upstream file; see the lessons for the whole-tree variant.

## After merging an upstream release

Run `tests/test_fork_patch_guards.py` after every upstream merge. Each fingerprint failure
means upstream changed a function that a registry patch wraps. For each failure:

1. Review the wrapper in its topic module (`omnigent/_fork/windows_*.py`) against the new
   upstream code. Check the raised and returned types and any new keyword arguments.
2. Update the fingerprint with `python dev/fork/print_patch_fingerprints.py`, and paste the
   value into the matching `Patch(...)`. Do this only after the review.

Other guard failures (injected names that now exist upstream, changed proxy call counts,
patched names used in a `python -m` module's `main()`) need a fix in the wrapper, not only a
new fingerprint.

Audit clean merges as well as conflicts, starting from the
`isolation-footprint.ps1` overlap list: factory arguments, status wrapping,
environment/correlation, launch-failure cleanup, hook/readiness keywords, new
upstream hooks or call sites with no Windows transport yet, and actual test
injection owners. Prefer the existing backend injection seam to
restoring stale test-only exports. Inspect skip decorators by owning symbol
after clean applies and preserve both upstream and fork assertions. Run
`.github/scripts/ci/audit-platform-markers.py`, `audit-windows-contracts.py`
and `audit-windows-delta.py` after the merge.

Use topic commits and maintain the ledger while working. Follow `AGENTS.md`
hooks before committing; inspect actual hook definitions on Windows and record
permitted underlying-tool substitutions and unrun hooks honestly. Preserve
attribution. Do not commit raw transcripts, credentials or demo captures.

## Validate and count attempts honestly

- Run focused native Windows checks first; collect broader tests separately.
  Use current helper/CI selections and verify Python imports the chosen source.
  Many native-Windows suites have pre-existing failures; compare against a
  baseline run of the unmodified source with `scripts/run-tests-per-file.ps1
  -Baseline`, which also isolates worker crashes and hangs to one file.
  Real psmux is serial with private data/session names; isolate homes, ports
  and installer prefixes. Never terminate unowned processes.
- Diagnose failed nodes before repeating a broad sweep. Separate introduced
  defects, pristine-target failures, platform scope and optional dependencies.
  Preserve a skip inventory; do not install unused Databricks support.
- Read raw summaries/JUnit. A non-blocking green job is not a passing suite;
  timeout is incomplete. A retry pass does not prove the earlier root cause.
- Track the user's push/retry counting rule in one shared ledger before each
  round, across coordinator/workers/handovers. Count documentation-only pushes
  when included. Batch independent known fixes; avoid rerunning full E2E for
  unchanged input closures. Reserve handover capacity or record results
  externally without another push. Historical attempt caps are not defaults;
  read the current record rather than carrying forward an old allowance.
- Once a resource or executable is policy-denied, do not retry via aliases,
  other tools or recreated environments. Record the blocked scope and use
  independently permitted checks. Remote checks need current authorization.
  A user's manual command fragment is not a verified hook pass.

## Publish only within current scope

For authorized pushes/Actions, use explicit repository and branch; verify each
run's `headSha`. GitHub Actions is enabled on the fork. Runs are dispatched
manually (`gh workflow run <file> -R MusicPartner/omnigent --ref <integration branch>`),
by the user or by an agent the user has authorized for the current task, and
only the affected workflows. `fork-release-ci.yml` has no push trigger. It keeps `pull_request` and `workflow_dispatch`, and fork validation is run by manual dispatch. Upstream-owned workflow files on main are not edited: changes to main are out of scope for integration work, and every upstream sync would restore them. Main's workflow files carry no `schedule:` triggers (verified 2026-12-01; no scheduled run since 2026-10-20). A sync of main can start upstream push workflows: the 2026-10-30 and 2026-10-31 syncs did (CI, UI Preview and web Tests failed on 2026-10-30), and the 2026-12-01 sync started none. Inspect triggers and disabled workflows before
any authorized dispatch.
Do not reactivate main schedules or upstream publishing as an integration side
effect. Validate fork release, integration, backend E2E, UI/Browser Contract
and Docker as applicable. Default Docker verification to `publish=false`.
Avoid duplicate dispatches that cancel each other.

Associate every result with its source SHA and relevant input closure. Earlier
passing runs are never relabeled as final-SHA runs. Download source-matched CLI
and desktop artifacts when in scope; verify core/client/UI versions, packaged
modules, source metadata, clean-wheel imports and disposable install/uninstall.
Version labels alone do not identify a build. Distinguish dev/unsigned/opt-in
artifacts and human acceptance from production release claims.

Provide exact artifact/launch instructions, refs, topic dispositions, evidence,
intentional support limits and rollback. Follow human checks in the lessons.
Update the record and this skill with demonstrated reusable lessons only.
Keep a reviewed skill copy in the maintained lineage, not just an untracked
old checkout. Index final results and limits without raw private logs or an
extra push after the allowance is exhausted. See [current and historical
evidence](./references/sources.md) and [Windows lessons](./references/windows-lessons.md).
