# Windows isolation — new-session handover

> Archived 2026-12-01. Section 0 is carried into the "Current status" section of [WINDOWS-ISOLATION-ROADMAP.md](../WINDOWS-ISOLATION-ROADMAP.md). Remaining sections are historical.

Written 2026-11-01. **Session state: paused for handover.** This finishes the
handover request, not the overall implementation plan. No local worker is
active. Existing GitHub Actions can continue independently; their last read
is recorded below, not inferred future completion.

## 0. Current state (updated 2026-11-30) — supersedes older statements below

- **Working location:** the single checkout `D:\Develop\Source\OpenSource\_AI\Omnigent\omnigent` on `windows-parity/v0.20-isolation-p3-p5`, pushed to origin at `eb4523f45`. No other worktrees or local branches exist. All old per-release worktrees were removed; uncommitted work was backed up first (`_evidence\uncommitted-work-backup-20261130`, `_evidence\consolidation-backup-20261130-run2`).
- **Isolation commits (oldest → newest):** `02920b3cf` restores 58 upstream workflow files (fork-only `fork-housekeeping.yml`, `fork-release-ci.yml`, `upstream-sync.yml` kept); `b40becf3b` moves fork tests to sibling files; `a8e63446f` bridge uses upstream `shlex`; `e47acb505` bridge hook settings use upstream construction with append-only Windows overrides; `ca3497414` `native/mux.py` `terminal_mux_program`; `b589e8a3c` skill docs for single checkout; `87c7e4d6c` runner/host/server upstream shape; `ac3ac709e` harness leaf modules; `eb4523f45` web fork edits outside upstream hunks.
- **Remote budget:** the user granted a fresh allowance of **5 coordinated remote rounds, 0 used**. The older "3/5 used, two left" counter in this document is historical.
- **GitHub Actions:** disabled for the whole `MusicPartner/omnigent` repository by the owner's choice. Do **not** enable it; the user triggers needed runs manually. Pushes run no workflows.
- **Sub-agents:** cheap bulk work uses `Claude Haiku 5.5 (Heroma)`; complex work uses `Claude Sonnet 5.5 (Heroma)`. The GPT-6 Luna selector mentioned below is historical.
- **Workflow policy:** upstream workflows are restored to upstream (no `main` guard or schedule edits) to reduce release conflicts; automation policy lives in repository settings. Fork edits remain in `docker-build.yml` (GHCR publish dispatch), `lint.yml` (`workflow_dispatch`), `windows.yml` (fork test paths) and `.github/scripts/merge-ready/required.sh`; moving them to fork-only files is open isolation work.
- **Next release:** upstream v0.23.0 (`033963227a3b54803ae00c5ef0f0f6fe97f5549d`) is out. Dry-merge conflicted-file count: 70 at start → 50 → 49 → 49 → 34 after step 4. Per-file: `bridge.py` 14→8 (remaining shared policy); runner/host/server 19→9; harness leaf files 20→1; `WorkspacePicker.tsx` 0. Next step: create `windows-parity/v0.23-integration` and a history-preserving merge of v0.23.0 (see the roadmap section "v0.23 isolation preview and conflict reduction").
- **Gate 0** remains open as described below; #35 artifact acceptance is complete.

## 1. Goal and sequence

The goal is to keep Windows integration as separate as practical so future
stable releases are easy to integrate and the fork is easy to maintain.
Prefer narrow OS mechanics behind stable facades and fewer changes in shared
upstream owners. More Windows modules alone do not demonstrate improvement.

Latest user direction: continue the existing plan; **after it finishes**, do a
complete inventory of all Windows integration points and identify further
simplification/separation opportunities. Use the current plan/inventory as
the base, not a replacement. The complete follow-up is already planned locally:

**A–E closeout → F complete census → G reviewed/ranked decisions → H approved
small batches → I measured acceptance and handover.** Only preparatory planning
is concurrent. F's accepted-source freeze and actual census start after the
current-plan Gate 0 closes. No complete census has been executed yet.

## 2. Authoritative source — the consolidated `omnigent` checkout

**Updated 2026-11-30:** the separate `omnigent-v020-isolation` worktree was removed; this branch is now checked out in `D:\Develop\Source\OpenSource\_AI\Omnigent\omnigent`, the only working location.

| Item | Last verified value |
| --- | --- |
| Checkout | `D:\Develop\Source\OpenSource\_AI\Omnigent\omnigent` |
| Branch | `windows-parity/v0.20-isolation-p3-p5` |
| Local HEAD and live origin (2026-11-30) | `eb4523f45` (pushed to origin) |
| Origin | `https://github.com/MusicPartner/omnigent.git` |
| Upstream URL | `https://github.com/omnigent-ai/omnigent.git` — not a configured remote |
| Exact current upstream v0.20.0 | `bfd8ab5624e34aa72c01fb451e11c2a0e1aae3ee` |
| Previous upstream v0.19 | `d43340fec4e7d2d767f319d715e84aa82f4d1bc8` |
| Validated v0.20 integration | `a67684ae0fc2299c8efc2e5f37824c71c8f044a6` |
| Original isolation basis | `e1714c416d2608f7bfd5bf4ea93ee81b108d7311` |
| Original published package | `96ee061d690a26ef37f9d432a98231105fa68d9f` |
| B/C ownership checkpoint | `15f11e64929bfeb65bab3513ba43ed73c6fcadba` |
| Runtime/cache checkpoint | `3c191b8bba11f7abcb585a7c613206c10f53edc1` |
| Accepted reset round 1 | `836f308e79f4231e8f9e2efe2aea70d7eabab69b` |
| Accepted reset round 2 | `0cc1d8063ce5d7b2ab5df67231b29ed481a09bc7` |

Before acting, verify the checkout is on that branch at the expected HEAD. Terminal cwd and editor activation can drift; anchor commands to the checkout path and use absolute file reads. Workspace-indexed search and cheap agents have returned stale content before. Verify actual Git identity, input refs and current diffs, not just a prompt cwd.

Read the selected `AGENTS.md`, applicable scoped guidance,
`.github/FORK_MAINTENANCE.md`, and maintained
`.claude/skills/omnigent-release-integration/SKILL.md` before resuming.

## 3. Working tree and preservation

Index was empty; HEAD/live origin matched the full 752eb023e SHA at handover.
Existing local plan changes, **not yet committed/published**:

- `docs/windows/WINDOWS-ISOLATION-ROADMAP.md`: complete Gate 0/F–I plan,
  current snapshots and explicit paused execution state.
- `docs/windows/WINDOWS-INTEGRATION-MAP.json`: only #22/#35 publication/status
  reconciliation; strict schema v1 and IDs 1–37 remain unchanged.
- `docs/windows/README.md`: links to the current roadmap/map. The user flagged
  possible intervening edits; it was reread. Preserve it, do not overwrite.
- This handover is a new untracked documentation file.

Three older excluded paths remain local and must not be silently staged:

- `tests/inner/test_sandbox.py`: safe-subset batch-launcher regression.
- `web/electron/src/omnigent_cli.js`: auth-only DATA_DIR correction.
- `web/electron/test/omnigent_cli.test.js`: auth/path tests and related fixtures.

These were byte-hash-preserved through round 3 commit/push and subsequent
planning hooks. Handover captures hashes before its edits and verifies existing
files are unchanged except the deliberate roadmap pause section. No cleanup,
stash/reset or broad line-ending rewrite is authorized.

The previously flagged `tests/runner/test_routing.py` and
`tests/runner/transports/ws_tunnel/test_transport.py` were reread in the preceding
continuation and matched committed HEAD. They are not currently dirty; reread
again if the new session receives an edit warning.

## 4. Publication budget and boundaries

**Active reset allowance: 3/5 coordinated rounds used; TWO remain.**

| Reset round | Commit | Coordinated validation |
| --- | --- | --- |
| 1 | `836f308e…` | Fork/Lint/Integration accepted, actual cache/install roundtrip |
| 2 | `0cc1d8063…` | Fork/Lint/Integration accepted, actual CLI manifest verified |
| 3 | `752eb023e…` | Desktop checker/gate and #22 tests published; acceptance pending |

Historical original rounds remain evidence and do not consume the reset cap.
One correction/push/validation batch, a rerun batch, or docs-only publication
uses one round under the shared ledger. Read-only monitoring/downloads do not.
No round 4 is allocated. Handover creation does not reset the allowance, push
documentation or dispatch tests. Batch local docs with a later justified package,
if authorized; do not spend a round only to update statuses.

Preserve current scope: no PR/main promotion, production release/images,
signing/native-default/architecture changes, WSL, history rewriting, force/reset,
hook bypass, real-user installation/PATH/credentials, foreign-state tests,
unowned process termination, implicit launcher API or lock/ACL policy changes.
New G/H candidates or a different stable target need applicable fresh scope
and limits. Existing publication approval is not blanket authorization.

## 5. Exact-SHA Actions — do not redispatch

All three run `headSha` values were verified as
`752eb023e82b40bb23b37d081c7e39b547815412` during handover preparation.

| Workflow | Run | Last actual status |
| --- | --- | --- |
| Fork | [41340485909](https://github.com/MusicPartner/omnigent/actions/runs/41340485909) | In progress: both preparation and Linux succeeded; native Windows running |
| Lint | [41340488144](https://github.com/MusicPartner/omnigent/actions/runs/41340488144) | Completed success |
| Integration | [41340490724](https://github.com/MusicPartner/omnigent/actions/runs/41340490724) | Completed success |

Fork job IDs: preparation Ubuntu `124949218921`, Windows `124949219160`,
Linux `124949954902`, native Windows `124949954952`. Artifact jobs were not
present in the last job listing; no new-SHA artifact acceptance is claimed.
Read current results on resume. No automatic cancellation, rerun, sleep/poll
loop or repeat dispatch. Diagnose the first actual failure before another batch.

## 6. Completed work and limits

- **A/original #1–10/#17:** source-labelled release tooling, status/mux audit,
  separately approved relay/liveness correction, pure workspace paths, Pi argv
  and popup encoding are published. Do not redo these owners.
- **B #32–34:** strict owner map/delta tool, exact-release profiles, bounded
  import/facade and required-execution audits published. Frozen inputs/fixtures
  remain unchanged; workflow eligibility/permissions stay workflow-owned.
- **C #15:** shared PowerShell receipt/preflight/inventory/cleanup and UV env
  restoration published. Source-derived CPython 3.12 cache allowance corrected
  a real artifact roundtrip failure; actual install/import/reinstall/sentinel
  refusal/uninstall/missing-noop roundtrip accepted at 836f308e.
- **C #11/#12:** supplied local Windows content search uses isolated direct
  Python argv; ANSI transport corrected with Windows ASCII-escaped JSON.
  Local Windows tools reuse the stdout protocol; POSIX fd 3 retained. Real
  plain/offline uv Unicode/state/secrets/cancel tests and CI passed.
- **D #36:** scoped LF checkout attributes plus disposable real checkout tests
  published. Literal whole-web pnpm gate/broader hooks remain open.
- **D #35 CLI:** checker published and actual uploaded record verified at
  0cc1d8063: three wheels, 13 files, actual empty embedded core commit plus
  three selected Git fingerprints. Native asset unsigned/approval false.
- **D #35 desktop:** separate ZIP/ASAR metadata/integrity/digest checker,
  shared synthetic fixtures/unit/CLI tests, two-OS gate and candidate-only
  pre-upload checker published at 752eb023e. New-SHA acceptance is pending.
- **D #22:** nearest test-only real httpx cache/separation/close/cache-clear,
  retained registry/WebSocket ownership and queued cancellation id/reason,
  no duplicate frame on repeated close. Existing router-close delegation was
  already tested. No new production abstraction or transport policy change.
- **F–I:** complete follow-up plan prepared/validated locally; actual census,
  ranked review, approved batches and measured handoff are not executed.

Receipt guards are not hostile-writer/race-free security. Selected fingerprints
and builder-authored ASAR metadata are not whole-source/signed attestation.
ZIP metadata bounds do not make central-directory parsing adversarial-safe.
Logical response caps do not bound `communicate()` memory. Captured grids are
not raw control/ConPTY. Job Objects are not filesystem/network isolation.
Facade existence/static imports are not signatures/dynamic consumer proof.

## 7. Immediate resume sequence

1. Load this handover, maintained skill, source guidance, master roadmap and
   map. Verify root/branch/full HEAD/live origin/index/dirty paths. Preserve all
   existing edits and detect any new foreign changes before working.
2. Mark desktop acceptance (#21) in progress only when resuming actual work.
   Read the three existing run results and verify full `headSha` again. If fork
   remains running, do other approved work or end the turn; no polling loop.
3. If fork finishes successfully, inspect actual desktop checker/pre-upload,
   CLI record/reverify/install roundtrip steps and raw tests. Download exact-SHA
   artifacts to a **new external destination**, e.g. `remote-752eb`; check for
   existing files before reuse/ambiguous retry. Do not overwrite earlier evidence.
4. Independently inspect current desktop ZIP with
   `.github/scripts/ci/verify-windows-desktop-provenance.py`, explicit
   `--archive`, `--expected-version 0.20.0`, and full `--source-sha` 752eb023e.
   Record actual digest/size/ASAR version/source/dev/main. No Electron launch
   or product signing claim follows from that checker.
5. Verify the actual downloaded CLI `BUNDLE-PROVENANCE.json` with
   `verify-windows-bundle-provenance.py`, explicit `--bundle-dir`, expected
   version/full SHA and `--repository-root` selected root; **no write-manifest**
   on downloaded evidence. Retain actual empty field/fingerprint/native status.
6. Audit downloaded startup XML with the existing `windows-status-fallback`
   group: exactly three required cases executed/no skips/failures/errors.
   Count actual broad records/skips/failures/errors. Do not relabel old counts.
7. Mark accepted work complete only after actual proof. Update source-qualified
   records locally; no extra status-only push. Then address Gate 0's remaining
   finite items or explicit reviewed dispositions before F execution.

## 8. Remaining current-plan decisions

**Mandatory carryover:** every unfinished/partially completed A–E item below
and every planned F–I item remains in the same plan for the new session. The
session pause is neither completion nor deferral approval. Recreate these
unchecked tasks in the new chat checklist; retain original IDs, source-qualified
completed substeps, evidence, exclusions, dependencies and budget. Do not start
only the new inventory and abandon the older unfinished work.

- [ ] #35 round 3 artifact/result acceptance — publication already completed.
- [ ] C #8 launcher consumer/argv/support/cleanup contract.
- [ ] #13/#14 excluded Electron auth/discovery review and required gates.
- [ ] #16/#25 encoding, distinct concurrency semantics and privacy decisions.
- [ ] #27/#36 legitimate pnpm and broader normal-hook reproducibility.
- [ ] Selective D #18–28 and historical #1/#17/#32/#34 REVIEW/acceptance gaps;
  explicit maintain/defer decisions and still-unperformed human/vendor checks.
- [ ] E #37 exact-target rehearsal and scorecard.
- [ ] Later authorized handling of local plan/map/README/handover publication;
  no standalone status push or reset of the two remaining rounds.
- [ ] After Gate 0, F complete census, G point review/ranking, H approved
  simplification batches and I measured acceptance/recurring handoff.

| Item | Next work / blocker |
| --- | --- |
| C #8 | `%*` percent expansion/ampersand splitting reproduced; verify all filename consumers/support/cleanup and decide contract before R. Preserve `create_exec_launcher(...)->str` and native/signing defaults. |
| #13/#14 | Local auth-only Electron fix excluded; no daemon/cache migration. Required whole-web pnpm gate unpassed. Actual minimal-PATH discovery reproduction before changing precedence. |
| #16/#25 | Windows lock non-exclusion proved, not duplicate refresh/lost update or ACL safety. Decide distinct lock purposes/semantics; synthetic causal tests before R. ASCII JSON roundtrip means implicit readers alone do not prove encoding bug. |
| #36/#27 | Legitimate pnpm discovery/frozen dependencies/normal hooks; no fake shim/preflight bypass/global config/mass rewrite. Direct Prettier result is scoped, not required wrapper pass. |
| Other selective D | Keep sufficient existing seams/tests; identify actual gaps, not blanket refactoring. |
| E #37 | Needs accepted source and selected exact target; same-v0.20 characterization can be proposed, not implicit next-stable merge. |
| #29–31 | Separate ConPTY, hardened sandbox and signing/native/ARM/service/self-contained capability projects, not maintenance prerequisites. |

Gate 0 requires completion or explicit maintainer-approved defer/keep with a
reason, owner and reopening condition. An audit complete is not a fix complete;
green selected Actions are not full plan completion.

## 9. Full inventory follow-up already planned

The current map has 34 boundary rows, 162 unique declared paths and IDs 1–37;
it is an owner map, not a full symbol/consumer census. Its strict v1 validator
rejects arbitrary fields/new IDs. Plan a compatible versioned extension only
when implementing F tooling; F–I are packages, not new integration point IDs.

Selective planning snapshot at 752eb023e: 6,938 tracked paths; 261 lexical/name
candidates. Previous-stable d43340fe → fork has 1,596 cumulative changed paths
(includes imported upstream), 155 prefix/equal mapped and 1,441 review paths.
Current stable bfd8ab56 → fork has 453 residual paths, 146 mapped and 307 review
paths. These are triage counts, not Windows defects/missing-feature counts.
Markers, directory names and passing CI cannot prove completeness.

F reconciles existing ledgers/map, all tracked domains, indirect platform
assumptions, actual static/dynamic/CLI consumers, renamed/deleted/shared deltas,
test collection/execution and support docs. Each point needs source-qualified
owner/symbol/caller/contract/platform/dependencies/fallback/tests/decision/limits.
Zero unexplained candidates is the gate, not zero Windows code or skips.

G reviews every point: keep, neutral extract, consolidate identical mechanics,
upstream portable correction, remove target-covered/obsolete delta, correct
separately or defer/project. Rank actual shared-file churn/coupling/risk and
verification cost, not number of modules. H implements only approved small
A/E/R/F-attributed batches; I repeats comparable scorecard/rehearsal and updates
handover. Shared auth/trust/grants/lifecycle/protocol/update/traversal policy
must stay canonical. Do not merge different lock or state ownership contracts.

## 10. Environment, tests and cheap agents

- Native Windows PowerShell; `.venv\Scripts\python.exe` in selected root was
  Python 3.12.14. Terminal activation is not editor-interpreter proof.
- Normal hooks: `PYTHONUTF8=1`, `UV_NO_SYNC=1`, prepend Git `bin` for Git Bash,
  not System32 WSL Bash. Use normal commit/push hooks, never bypass.
- Real ANSI transport checks set `PYTHONUTF8=0`, assert UTF-8 mode disabled,
  then restore the environment. Serial native/index operations; pytest
  `--reruns 0`, not `--retries`; focused one-shot commands synchronous.
- Node 24.21.0 local versus Node 22 CI; cached pnpm 11.15.1 lives under
  `C:\Users\keivan.kechmiri\AppData\Local\node\corepack\v1\pnpm\11.15.1`.
  Node invocation of its `bin\pnpm.cjs` works; nodejs `pnpm.cmd` was absent,
  Corepack cmd present. Required wrapper failed nested dependency-install
  discovery before Prettier; do not fabricate a successful gate.
- Normal EOL/format hooks may fix files and exit nonzero; reread and rerun.
  System Git autocrlf true; scoped web LF attrs do not rewrite old checkout.
- Requested cheap selector: **`GPT-6 Luna (Copilot) (heromallm)`**, user-stated
  ID `github-copilot:gpt-6-luna`. Selector accepted; actual runtime provider ID
  not exposed. Do not claim verified runtime ID or change global settings.
  Read-only inventories/mechanical tests are delegated; coordinator owns
  ambiguous API/policy and final reconciliation. Require exact root/ref/path
  evidence; stale agent findings have been rejected against real source.

## 11. Evidence and documents

Primary maintained files:

- [Master roadmap](../WINDOWS-ISOLATION-ROADMAP.md), including paused state and
  complete Gate 0/F–I scope, verification, approval and rollback.
- [Canonical owner map](../WINDOWS-INTEGRATION-MAP.json).
- [Documentation index](../README.md).
- `.github/FORK_MAINTENANCE.md` and dated release/P0 ledgers. Committed top
  snapshots can predate publication; this handover is the current resume record.
- Persistent `/memories/repo/windows-parity-handover.md`; session plan memory
  is supplementary and not a durable replacement for the maintained roadmap.

External evidence root:
`D:\Develop\Source\OpenSource\_AI\Omnigent\_evidence\v020-isolation-implementation-20261101`.

| Evidence | Actual recorded result |
| --- | --- |
| `reset-round3-prepublication.xml` | 184 passed in 8.28s; normal commit/push hooks also passed |
| `d22-desktop-final.xml` | Separate 184 passed in 8.59s after normal hooks |
| `d22-baseline.xml` / `d22-expanded.xml` | 33 baseline / 77 expanded; different selections, not 44 new tests |
| `complete-plan-register.xml` | 41 passed in 3.14s; strict map/workflow preservation and local links checked |
| `remote-0cc1/` | Four downloaded exact-SHA artifacts; actual CLI manifest verified, startup 3 executed/0 skips, broad 4,556 records/233 skips/0 failures/errors |
| `remote-836f/` | Accepted cache/install/refusal/uninstall artifact checkpoint; source-matched records retained |

No `remote-752eb/` download was present at handover. Current 752eb artifact
results must be obtained on resume, not borrowed from earlier directories.
Prior 0cc1 desktop ZIP: 149,172,508 bytes; SHA-256
`50e4a1186c1795731a2bc7a30ab7aa3b9d16c2e2b7f4e87ddd0606f96ff9babc`.
It passed the local checker at its own SHA, before the checker was published;
that is not new-SHA remote checker acceptance. Native asset remains unsigned,
`release_approved=false`, digest
`011ae61efaf1c095af2f2bb9c756244e44049ddcabef5b2be9f324b03645abd9`.

Human acceptance later: in a disposable environment use spaces/Unicode paths;
confirm real paste and Stop/follow-up, then Quit preserves independent CLIs.
Disposable install/import/reinstall/sentinel refusal/uninstall must not target
real-user prefixes or User PATH. Screenshots/evidence stay external, not tracked
just for PR media. No human acceptance is asserted in this handover.

## 12. Copyable new-session request

> Read `docs/windows/WINDOWS-ISOLATION-HANDOVER-2026-11-01.md` and the maintained
> `omnigent-release-integration` skill in
> `D:\Develop\Source\OpenSource\_AI\Omnigent\omnigent`, the consolidated checkout.
> Resume the Windows isolation work from published `eb4523f45` on
> `windows-parity/v0.20-isolation-p3-p5` (pushed to origin). Reverify source,
> origin, index and all local edits. The v0.23.0 integration is next: create
> `windows-parity/v0.23-integration` and a history-preserving merge of
> `033963227a3b54803ae00c5ef0f0f6fe97f5549d`. Do not redispatch old runs
> 41340485909, 41340488144 or 41340490724. Remote budget: 5 rounds, 0 used.
> GitHub Actions stay disabled; the user triggers runs manually. Preserve the
> three older excluded files and local complete-plan docs. Continue current A–E
> work or explicit reviewed dispositions; carry over EVERY unfinished/partial
> task in section 8 and the master plan, not just the new inventory. Restore
> the checklist without resetting completed substeps or treating pause as done.
> Only after Gate 0 closes execute F–I's
> complete inventory and simplify/separate plan. Keep shared policy upstream-owned,
> neutral extraction separate from portability fixes, and use the requested
> `Claude Haiku 5.5 (Heroma)` (bulk) or `Claude Sonnet 5.5 (Heroma)` (complex) sub-agent selectors. Reference original
> item IDs and update the chat plan after each major step. Reconfirm applicable
> implementation/publication limits before new contracts or follow-up batches.
