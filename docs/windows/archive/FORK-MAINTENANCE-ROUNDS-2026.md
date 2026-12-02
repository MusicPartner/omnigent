# Fork maintenance: dated round logs (2026)

> Archived 2026-12-01 from `.github/FORK_MAINTENANCE.md` lines 11-265. Historical round logs and superseded
> policy text (including the old Actions and push-trigger wording). Current policy: `.github/FORK_MAINTENANCE.md`.

## Current accepted CLI provenance and desktop/D22 package (2026-11-01)

Selected HEAD and live origin were reverified at
`0cc1d8063ce5d7b2ab5df67231b29ed481a09bc7` on
`windows-parity/v0.20-isolation-p3-p5` in `omnigent-v020-isolation`.
**Reset allowance: 2/5 used, three remaining.** Fork **41337206027**, Lint
**41337208884** and Integration **41337239841** completed successfully at
that full SHA. Both CLI and desktop artifacts were downloaded externally.

The actual CLI provenance record independently matches three wheels, 13
files and three source fingerprints for the empty embedded commit fallback.
Native approval remains false/unsigned. Startup raw JUnit has three executed
cases and no skips/failures/errors; broad Windows has 4,556 actual records,
233 skips and no failures/errors. The desktop ZIP's actual embedded version,
source/dev identity and digest pass the new local checker, not a gate in those
published Actions. This is neither signed attestation nor GUI acceptance.

Reset round 3 is allocated, not yet consumed, for the separate desktop checker,
shared synthetic tests, candidate-only pre-upload gate and D #22 test-only
client-cache/close/queued-cancel assertions. Normal ten-path hooks and the
combined 184-test selection passed. Existing build/upload policy, shared
runtime, frozen test groups and toolchain inputs remain unchanged. The three
older excluded Electron/launcher edits are preserved. After push, two rounds
remain; exact new-SHA desktop gate/artifact acceptance is required.

No main/production/signing/native-default/WSL/foreign-state changes are
authorized. C #8, locking/privacy, broad hook/pnpm reproducibility, excluded
Electron auth publication and E #37 remain open. See the
[master roadmap](../WINDOWS-ISOLATION-ROADMAP.md).

## Historical reset round 1 accepted checkpoint (2026-11-01)

Latest published HEAD and live origin were reverified at
`836f308e79f4231e8f9e2efe2aea70d7eabab69b` in `omnigent-v020-isolation`,
branch `windows-parity/v0.20-isolation-p3-p5`. Reset budget: **1/5 used,
four remaining**. Fork **41333606690**, Lint **41333609058** and Integration
**41333611385** completed successfully at that full SHA, including both
Windows artifacts. C #15's cache/reinstall/sentinel-refusal/uninstall and UV
environment-restoration roundtrip passed. Raw startup JUnit has three
executed cases with no skips/failures/errors; broader Windows has 4,556 actual
records, 233 skips and no failures/errors.

Read-only downloaded CLI inspection matches three wheel versions, three
selected Git source fingerprints and the installer/uninstaller/helper bytes.
The actual core commit field is empty; native approval remains false/unsigned.
Desktop ASAR records 0.20.0, the exact source commit and dev build identity;
this is not GUI, signing or production acceptance. No historical artifact
was modified or given a provenance manifest.

D #35's separate checker/shared fixture/unit/CLI tests and candidate-only
record/reverify gates are local; the current 59-test suite passed. The next
coordinated package also reconciles these status records and uses reset
round 2 only when published. It needs actual uploaded-manifest verification
at its new SHA. Assembler bytes, workflow policy and shared pins stay unchanged.
C #8, locking/privacy, desktop consistency automation, broader hook/pnpm
reproducibility and E #37 remain open. Older Electron/launcher edits stay
excluded; no main/production/signing/native-default/WSL/foreign-state changes
are authorized. See the [master roadmap](../WINDOWS-ISOLATION-ROADMAP.md).

## Historical allowance reset before correction publication (2026-11-01)

Latest published HEAD and live origin were reverified at
`3c191b8bba11f7abcb585a7c613206c10f53edc1` in `omnigent-v020-isolation`,
branch `windows-parity/v0.20-isolation-p3-p5`. The user reset the allowance
to **five fresh coordinated remote rounds: 0/5 used, five available** before
the next publication. Prior rounds remain historical; this does not authorize
main promotion, production publication, signing/native-default changes, WSL,
history rewriting or real-user installation/PATH tests.

At 3c191, Lint and Integration passed; fork preparation and Linux passed,
but native Windows failed on ANSI search decoding and implicit-encoding
Unicode fixtures. CLI/desktop artifact jobs were skipped, so item 15's
generated-cache correction still lacks remote bundle acceptance. The next
reviewed package contains C #11's narrow ASCII JSON/UTF-8 fixture correction,
explicit ANSI CI control, D #36's scoped LF checkout attributes and real
checkout tests, preservation assertions and current pointers. Fresh local
ANSI selection: 74 passed, one real symlink-privilege skip; required real
search/plain/uv identities passed exactly once. Checkout/map/workflow: 42 passed.

The source-matched disposable LF export passed direct Prettier; recovered
pnpm 11.15.1 attempted dependency preflight and failed before formatting.
Do not claim the required pnpm gate passed. No dependency installation
completed or maintained-checkout mass rewrite occurred; the older two
Electron files and launcher test remain excluded. Reset round 1 is the
coordinated correction push plus fork/Lint/Integration dispatch, with actual
head SHA and complete installer roundtrip required. See the
[master roadmap](../WINDOWS-ISOLATION-ROADMAP.md) for remaining
C #8, locking/privacy, D #35 and E #37 decisions and acceptance limits.

## Historical roadmap checkpoint (2026-11-01)

Latest published checkpoint is
`15f11e64929bfeb65bab3513ba43ed73c6fcadba`, with normal commit/push hooks and
live-origin identity verified. Existing budget: **2/5 remote rounds used,
three remaining**. Lint, Integration, backend E2E, UI and nonpublishing Docker
passed at that SHA; fork Linux/Windows jobs passed and its CLI/desktop artifact
jobs finished: desktop passed, CLI installer roundtrip failed because normal
Python imports added bytecode after receipt creation. The downloaded startup
JUnit has three executed cases and no skips/failures/errors. Item 15's complete
artifact roundtrip has not passed. A local correction derives only exact
CPython 3.12 caches from recorded site-packages sources and keeps arbitrary
extras/reparse/type changes refused; all 107 owning installer tests passed
before final formatting closure. The next checkpoint batches that R with C11/12.

Local C items 11/12 now reuse supplied-environment direct Windows Python argv
and the shared stdout local-tool protocol. Final combined tests: 147 passed,
one actual symlink-privilege skip; normal hooks passed. Those runtime edits and
their candidate-only CI gates are not part of 15f validation. The 15f batch is
finished; its failed CLI result must not be relabelled. C item 8 remains a
separate filename/API
decision; C16/25 synthetic audit findings are in the master roadmap, without
an auth lock/ACL fix or security claim. Older paragraphs below are historical
pre-publication snapshots, not the latest branch or budget.

Use the [master Windows roadmap](../WINDOWS-ISOLATION-ROADMAP.md)
for all original items 1–31, new maintenance work 32–37, dependencies and
current progress. Packages A/B are validated locally; C item 15 is implemented
locally. Final hooks and source-matched CI/bundle roundtrip remain pending.
The published basis and live origin remain full
`96ee061d690a26ef37f9d432a98231105fa68d9f`; no local follow-up has a new result
SHA. The exact local test evidence and acceptance limits are in the
[November closeout](ISOLATION-CLOSEOUT-2026-11-01.md).

Item 15 uses the shared `scripts/windows_bundle_state.ps1` helper from
`install_windows_bundle.ps1` and `uninstall_windows_bundle.ps1`; the assembler
includes it in new bundles. `scripts/install_oss.ps1` is unchanged and outside
this fix. Nonempty receipt-free prefixes are refused, so review old installs
manually or use a fresh prefix; there is no automatic legacy adoption. The
receipt is an accidental-collision guard, not hostile-writer/race-proof
security. A failed fresh install may leave an unreceipted partial prefix for
manual review; uv's own partial changes are not transactionally rolled back.
Do not attribute the helper or its safeguards to historical 96ee artifacts.
The recommended disposable `-NoPath -SkipPsmux` manual roundtrip runs under a
throwaway account/VM: uninstall still calls the User PATH setter with a
filtered value, even if it is unchanged.

The user authorized one coordinated B/C checkpoint push and source-matched
Actions batch as existing round 2/5; this documentation update does not execute
that round or renew the cap. The checkpoint plan excludes local #13 Electron
files and the #8 safe-launcher test unless explicitly added. Current push plan
excludes web files due to a pre-existing whole-web standard Prettier finding.
The dated owner CSV and release ledgers remain historical evidence; current
status belongs to the roadmap and owner register.

## Post-v0.20 maintenance (2026-10-31)

Latest validated/published package is
`96ee061d690a26ef37f9d432a98231105fa68d9f` on the same isolation branch.
All six dispatched workflows succeeded. The [November closeout](ISOLATION-CLOSEOUT-2026-11-01.md)
records exact results, artifact identity, the missing real-startup selection
and its local correction, separate item 8 findings, and remaining acceptance.
Budget is **1/5 remote rounds used, four left**; no new push/dispatch at closeout.
The approved auth-only DATA_DIR fix and item 15 installer safeguards are local
follow-up; daemon/cache ownership remains unchanged. The existing two-OS
desktop steps reach the auth suite, not yet remotely validated. Earlier e1714
and pre-item-15 status paragraphs below are preserved historical snapshots.

Historical e1714 validated maintenance was
`e1714c416d2608f7bfd5bf4ea93ee81b108d7311` on
`windows-parity/v0.20-isolation-p3-p5`. All six source-labelled fork/lint/
backend E2E/integration/UI/nonpublishing Docker results are indexed in the
[v0.20 isolation plan](ISOLATION-PLAN-0.20.md).
The selected worktree and live origin branch were reverified at e1714;
the old editor checkout and release checkout are preserved.

Continuation is approved with **five remote rounds**, shared across pushes,
corrections, documentation publication and validation rerun batches; **0/5
used** at the [P0 checkpoint](ISOLATION-P0-2026-10-31.md).
P0 audits precede release tooling 4–6 and neutral extractions 7, 9 and 10.
Launcher item 8 and observable portability fixes remain separate. Shared
feature/status/lifecycle policy and main's manual-only automation stay
canonical. Historical paragraphs below do not restore exhausted permissions
or supersede the current acceptance limits.

Implementation topics and the allocated first publication/validation round
are tracked in the [current package record](ISOLATION-PACKAGE-2026-10-31.md).
The OSC transport/liveness R fix was separately approved at P0; it is not
hidden inside neutral extractions. Remote results remain pending.

The completed release is `a67684ae0fc2299c8efc2e5f37824c71c8f044a6`:
[fork41088395617](https://github.com/MusicPartner/omnigent/actions/runs/41088395617)
and [lint41088396527](https://github.com/MusicPartner/omnigent/actions/runs/41088396527)
passed. CLI/desktop artifact inspection also passed; human/runtime/migration
and vendor-sandbox acceptance remain separate. The older snapshot below is
historical, not the current outcome.

The new `windows-parity/v0.20-isolation-p3-p5` worktree starts at that release.
See [current isolation record](ISOLATION-PLAN-0.20.md) for the
five-iteration limit, uncommitted changes and verification gaps. Four shared CI
selection groups now have one literal argv owner; the Windows paste-load rule
uses the existing mux leaf. Shared composer/lifecycle/hooks remain canonical.
No main automation, automatic maintenance push trigger, release publication or
old release-branch edits were made. Maintenance Python/native acceptance has
not passed merely because the preceding release passed.

## Historical integration automation snapshot (2026-10-30)

The v0.20 integration branch's round-5 snapshot is
`5bb6bfceda028cc4e6914493bc43470178f0bdcf`. Lint **41083128167** succeeded;
fork validation **41083128407** completed with both 37-test source/candidate
contract runs passing and focused Linux checks passing (content search: 24
passed, 1 macOS skip, 125 deselected; capture: 5 passed). Windows psmux 3.4.0
checks passed (real psmux 11, chat paste 16, parsing 1). The portable Windows
suite had 1,327 passes, 170 skips and 11 subtests; focused Windows regressions
had 21 passes. Linux portable/focused suites had 1,450/1,295 passes respectively.
Only the blocking broad Windows gate failed: JUnit
reports 4,576 suite-attributed tests but 4,552 testcase records (subtest
accounting), with 1 failure, 0 errors and 233 skips. Its fixture sets `HOME`
but not `USERPROFILE`; Windows `pathlib` therefore reads no gateway environment.
A final test-only fixture repair sets both independently and keeps the cases;
production code is unchanged. Artifacts were skipped pending this gate.

Round 6 is planned as the final authorized push (5/6 used, 1 remaining before
push; 6/6 afterward). Its SHA and result are not yet known. Do not spend a
seventh round or push another status-only update; place final exact-SHA results
in the external evidence record at
`D:\Develop\Source\OpenSource\_AI\Omnigent\_evidence\v020-integration-20261030\FINAL-VALIDATION.md`.
Earlier UI, backend and Integration successes remain scoped to
`dfcf012803e7045cd25b29bee60f6184c9fac482`; the nonpublishing Docker success is
scoped to `9ba784ca2fd4eb44a8033cc3be07ffb12a5a869c`. Runtime/artifact/human
acceptance remains pending. See the [integration record](RELEASE-INTEGRATION-0.20.md),
[semantic ledger](RELEASE-INTEGRATION-0.20-ledger.csv), and
[upstream direction review](UPSTREAM-DIRECTION-0.20.md).
The optional upstream nonblocking Windows sweep is not a substitute for the
fork's blocking broader native Windows gate.

Preserve the workflow-only schedule removal at
`f9c0b39e004ffbe1261565d371866259716d0281` (19 paths) and the earlier
manual-only main policy below. The candidate removes all schedule declarations;
main-side automatic jobs are guarded without dropping non-main event interfaces
or changing existing dispatch inputs, reusable interfaces, or publication guards.
This does not authorize dispatch, publication, workflow reactivation, or promotion.

At the user's request, automatic triggers on `main` are disabled. The main-branch
workflow definitions are manual-only; reusable workflow-call interfaces and
existing manual inputs remain available. The workflow-only main commit is
`d8a23edf8b2e3f9531cfc70177b6a255a9415dbd`.

The v0.19 integration branch retains its own validation definitions. Its push
gate and explicitly dispatched lint, integration, E2E, UI and nonpublishing
Docker checks are separate from main automation. Do not re-enable main schedules
or push triggers when eventually promoting this branch. The flows described
below document the available maintenance design, not enabled main automation.

## Historical upstream release design (automatic main flow disabled)

1. `Sync upstream release` can be dispatched manually; its former daily schedule is disabled. It resolves the latest non-prerelease GitHub release from `omnigent-ai/omnigent`.
2. If that upstream release commit is already an ancestor of this fork's `main`, the workflow exits without changes.
3. Otherwise it creates `upstream-sync/<ref>-<run>`, merges the upstream release commit into that branch, and opens a PR to `main`.
4. The sync workflow explicitly dispatches `Fork release validation` on the sync branch. This is necessary because PRs created by the repository `GITHUB_TOKEN` do not themselves start ordinary PR-triggered workflows.
5. Review the upstream diff and merge the PR only after validation passes.
6. Automatic main validation remains disabled; a main merge is not permission to reactivate it or publish artifacts.

A merge conflict stops the sync workflow before it pushes a branch. The workflow summary lists the conflicted files so the integration can be resolved deliberately instead of silently preferring either side.

## Windows launch follow-up (2026-10-08)

Claude npm shims now prefer the installed native executable in the psmux and
SDK paths. Claude bridge control, attach/preflight, cost popups, and terminal
WebSocket liveness select psmux on Windows and tmux on POSIX. Regression checks
cover both selections and a real psmux bridge round trip. The fork workflow and
stable Windows subset include the new coverage.

The latest failed [UI run](https://github.com/MusicPartner/omnigent/actions/runs/37820784465)
counted the expected undelivered-message notice as an assistant reply. Both
attempts' Claude transcripts contained exactly two replies. The corrected
assertion passed when replayed against the failed browser DOM and still rejected
a duplicated reply. The corrected reconnect journey passed on its first attempt
in the [new UI run](https://github.com/MusicPartner/omnigent/actions/runs/37828738534),
and all ten shards plus Browser Contract UI passed.
The [fork validation run](https://github.com/MusicPartner/omnigent/actions/runs/37828737400)
on revision `2d43e9d95` passed, including the Windows installer artifact.
[Docker](https://github.com/MusicPartner/omnigent/actions/runs/37829582487),
[Integration](https://github.com/MusicPartner/omnigent/actions/runs/37829587308),
and [E2E](https://github.com/MusicPartner/omnigent/actions/runs/37829592170)
also passed. E2E needed one retry of only shard 3 after a test-server port
collision; the same revision then passed all 202 tests in that shard.

Local focused validation: 587 passed, 2 skipped, and 6 Unix-only checks
were deselected. The previously failing exit-status assertion exposed a dependency
limitation: [psmux 3.3.8 hardcodes status and signal fields](https://github.com/psmux/psmux/blob/66cf613/src/format.rs#L1416)
to zero. The Windows backend and Claude bridge now leave the exit status unknown
instead of reporting successful completion. The real-psmux test confirms pane
death, exact argv, environment removal, and cwd; the standalone Python launcher
still must preserve exit status 37. The fix passed on its first attempt.

Deferred pending a clear caller contract:

- Replace sandbox `%*` batch forwarding: some callers accept only an executable
  filename, so a Python executable plus launcher arguments needs an API change.
- Select quoting by the consuming shell instead of the host OS, including popups.
- Automate the supplementary real-Claude capture across supported versions.
  Local Win32 capture on Claude 2.1.294/psmux 3.3.8 proved the settings-file
  path and full 6,822-byte inline JSON unchanged, plus exact Setup-hook argv,
  cwd and environment removal. In psmux 3.3.8, `pane_start_command` formats
  the default shell and cannot prove child argv.

The [remaining-work plan, archived](PARITY-NEXT-STEPS.md) records researched
launcher options, shell consumers, CLI compatibility choices, and the separate
Windows auth-provenance gap exposed by the non-blocking unit sweep. That sweep
timed out in a POSIX helper fixture; the required Windows checks still passed.
No ownership checks were bypassed and no blanket test skips were added.

To repeat the new Windows checks from this worktree:

```powershell
.venv\Scripts\python.exe -m pytest tests/inner/test_claude_windows.py tests/test_native_mux.py tests/terminals/test_windows_psmux.py -n 0 -p no:cacheprovider -q
```

For a manual bridge check,
start a Claude Code session on this Windows host, switch between Terminal and
Chat, send `Reply exactly: parity ; %PATH% Å`, and confirm one matching reply
and a connected terminal.
