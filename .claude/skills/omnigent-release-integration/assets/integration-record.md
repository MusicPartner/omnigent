# Windows release integration record

## Scope and refs

- Date, operator and request:
- Fork URL/source branch/full SHA:
- Previous upstream stable tag/full SHA:
- Actual Git merge base/full SHA and difference from previous stable:
- Target upstream tag/full SHA and provenance:
- Selected merge/replay strategy, branch basis and reason:
- Integration branch/worktree/full SHA:
- Recoverable source ref and non-destructive rollback:
- Foreign edits, worktrees and installations to preserve:
- Current permissions: plan, implement, commit, push, Actions, publishing:
- Accepted differences, exclusions and policy-blocked resources:
- Missing/partial history and evidence:
- Original v0.14 contracts, later extensions and current owner mapping:

## Upstream delta and Windows impact ledger (before merging)

- Scan report (`upstream-delta-scan.py`) path, refs and counts (new modules, flagged lines, patched modules changed, overlaps):
- Release notes read:
- Test growth and CI time budget (last green sweep duration, scaled estimate, job limits):
- Native Windows run of new and changed tests on the target tag and on the merged tree (host prepared: Developer Mode, Git `usr\bin` first on PATH):
- Footprint before and after (fork-edited upstream files, registry patches, marker entries):

| Feature/module or flagged area | Upstream files | Windows behaviour (evidence) | Disposition | Fork action (wrapper/leaf, support limit, marker, none) | Verification |
| --- | --- | --- | --- | --- | --- |

Dispositions: works as is; needs a Windows transport; upstream refuses on Windows; POSIX-only
test; unknown. No row may stay "unknown" at the merge gate.

## Isolation readiness

- Dry-merge conflicted files and blocks before/after isolation steps (label, count, report path):
- Conflict classes: version/lock, fork-edited upstream tests, shared policy, other:
- Clean-merging overlap list (`isolation-footprint.ps1`) and files audited:
- Overrides, wrappers and rebinding checked against target symbols/signatures:
- New upstream hooks/call sites lacking a Windows transport:
- Remaining isolation deferred, with reason and reopening condition:

## Topic ledger

Use a companion CSV for large inventories. Reconcile the total against all
fork-changed paths and account explicitly for excluded or deferred content.

| Topic | Old path | Target path | Behavior | Disposition | Upstream evidence | Dependencies/owner | Verification | Result commit/status | Explanation |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |

## Worker preflight and ownership

| Owned paths | Actual model | Actual cwd/branch/HEAD | Resolved input refs | Absolute evidence directory | Acceptance | Attempt limit/used | Result |
| --- | --- | --- | --- | --- | --- | --- | --- |

A prompt's cwd is not proof of execution there. Stop on mismatch. A missing or
policy-denied report does not count as completed evidence.

## Shared permission and attempt budget

| Round | Permission/counting rule | Source SHA | Push/dispatch/run IDs | Outcome | Remaining |
| --- | --- | --- | --- | --- | --- |

Count across coordinator, workers and handovers. State whether documentation
pushes and already-running checks count. Record renewed permission explicitly;
model/session changes do not reset a budget.

## Validation evidence

| Source SHA | Platform/selection | Exact command/run URL | Passed/skipped/deselected/errors | Raw summary/JUnit | Limits |
| --- | --- | --- | --- | --- | --- |

- Input closure unchanged since earlier checks, with path/diff evidence:
- Earlier runs not relabeled as final-source results:
- Policy-blocked scope, independent permitted checks and unrun hooks:
- New skip owners/capability reasons and retained portable assertions:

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

## Corrective batch (after the validated checkpoint)

Record the approval, the checkpoint SHA that artifacts and acceptance refer to, and one row per commit.

| Item | Commit | Change | Test evidence | Upstream-file footprint |
| --- | --- | --- | --- | --- |

## Handover

- Final refs, topic dispositions and differences:
- Workspace state: `git worktree list`, local branches (`git branch -vv`), stashes and `git status --short` after cleanup:
- Worktrees/branches/stashes created in this integration and whether each was removed:
- Next exact step and active run IDs:
- Remaining permissions/attempts and decisions:
- Config/data backup and rollback without downgrading migrated databases:
- Demonstrated lessons added to the maintained skill:
- Superseded assumptions and evidence:
- Maintained skill and post-check result locations if no push remains:
