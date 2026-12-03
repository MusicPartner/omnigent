# Windows isolation implementation roadmap

Updated 2026-12-01 (status snapshot below). This is the master roadmap; older release and
isolation records remain dated evidence, not current execution instructions.

## Central patch registry (current isolation mechanism, 2026-12-02)

Maintainer decision (2026-12-02): fork wrappers are applied from one central fork package,
`omnigent/_fork/`, and each wrapped upstream function is protected by a guard test. Upstream
contributions are not part of this step. Round budget is 20 CI rounds.

Mechanism:

- `omnigent/_fork/patches.py` holds a `Patch` record (module, attribute path, factory,
  fingerprint, reason). A post-import hook applies the patches when the upstream module is
  first imported. The hook wraps the loader, so shared loaders are never mutated.
- One activation line sits at the end of `omnigent/__init__.py`. `cli.py` keeps one
  `apply_main` line so that `python -m omnigent.cli` gets the same patches.
- Topic modules `omnigent/_fork/windows_*.py` register the patches. Leaf modules
  `windows_*.py` next to the upstream files hold the logic. Factories import leaves lazily, so
  `import omnigent` stays fast (the package costs about 1 ms).

Rules:

- Wrappers go in after the upstream import, not into upstream file bodies.
- Wrappers read the module's own `IS_WINDOWS` at call time.
- Off Windows a wrapper passes straight through to the original. The exception is a non-Windows
  fork feature, which keeps today's behaviour on every platform.
- Never copy an upstream function body into the fork.
- A branch in the middle of an upstream body keeps one call into a leaf.
- Guard tests live in `tests/test_fork_patch_guards.py`. Each patch has a fingerprint: a
  sha256 of the normalised AST of the original upstream object, first 16 hex characters.
  The test also checks that injected names do not already exist upstream, that proxy call
  sites keep their pinned counts, and that modules run with `python -m` do not use patched
  names in `main()`.
- When a guard fails, upstream changed a wrapped function. Review the wrapper first. Then update
  the fingerprint with `python dev/fork/print_patch_fingerprints.py`.

Limits:

- Branches in the middle of an upstream body stay as one call into a leaf.
- Properties are supported since 2026-12-03: a patch on `Class.prop` wraps the getter and keeps the setter, deleter and docstring (use `functools.wraps`). The two former property edits are now patches.
- Only `cli.py` is patched for `python -m`. Other `python -m` modules are not patched; the guard
  test covers them.
- The registry holds 49 patches. 36 of them are unguarded (no fingerprint). These are injected
  names and module proxies, which fail loudly or are pinned by count.

Measurements (base `refs/upstream-release/v0.23.0`):

- Fork edits (diff hunks) in upstream `omnigent/` files: 328 at the merge `0086c554b`, 266 at
  `524ee65d5`, 149 at `50a9a3f7b` (46 files; 28 of them have one or two edits). That is -55%
  against the merge.
- Largest remaining: `claude_native/bridge.py` 21, `inner/os_env.py` 9, `native_cost_popup.py` 7,
  `cli.py` 7, `codex_executor.py` 6, `kimi_native/credentials.py` 6.
- Fork edits in upstream test files: 742 (unchanged; next target W-087).
- Trial merge against upstream dev main (`2691976ca`): 24 conflicting files at `7341a46bd`,
  16 at `524ee65d5`, 15 at `50a9a3f7b`. The only `omnigent/` file left is `omnigent/version.py`.
  The others are version, lock and test files.

Older seam guidance that conflicts with this section is superseded: the "append-only
`if IS_WINDOWS:` override" and "module-end rebinding" as the preferred seams, and the
per-item overrides in the Windows lessons. The earlier sections below are kept as dated history.
Current seam order: [Windows lessons](../../.claude/skills/omnigent-release-integration/references/windows-lessons.md#isolation-seams).

## Current status (2026-12-01)

Replaces the 2026-11-30 section 0 of `WINDOWS-ISOLATION-HANDOVER-2026-11-01.md` (now archived).

- Single checkout `D:\Develop\Source\OpenSource\_AI\Omnigent\omnigent`, branch `windows-parity/v0.23-integration`; no extra worktrees.
- Upstream v0.23.0 is merged (`0086c554b`). Dry-merge conflicted files: 70 at start, 34 after the isolation steps below, 32 after merge fixes ([RELEASE-INTEGRATION-0.23.md](RELEASE-INTEGRATION-0.23.md)). Current count (2026-12-02): 15 against upstream dev main, see the registry section above.
- Batch B (PRD corrective work) is on the branch: B1-B6, B8a, B8b and the CI commit. B8 continues; B7 is not started. Remaining work and decisions: [OPEN-WORK.md](OPEN-WORK.md).
- GitHub Actions is enabled on the fork. Runs are dispatched manually (see [FORK_MAINTENANCE.md](../../.github/FORK_MAINTENANCE.md), Release validation). Main has no `schedule:` triggers.
- Gate 0 (v0.20 track) is superseded for v0.23; its open deferrals are carried in OPEN-WORK.md (I15-I17).
- Current handover: [HANDOVER-CURRENT.md](HANDOVER-CURRENT.md).

## v0.23 isolation preview and conflict reduction (2026-11-30)

Upstream stable v0.23.0 (`033963227a3b54803ae00c5ef0f0f6fe97f5549d`) was released; v0.21.0 is `2f636330cc6e28bfe1d22f741eda6db34a192d39` and v0.22.0 is `a9a0a163dc89e7945b2612b9d61488e7a157fa26`. Before integrating it, a read-only dry merge of this branch with v0.23 measured how the fork delta collides with upstream (1,227 upstream commits since v0.20; 3,481 upstream-changed paths; 453 fork-changed paths; 208 changed by both). The fork's 117 Windows-only leaf files produced **no conflicts**; every conflict was in a shared upstream file the fork still edits. The conflicted-file count is now the progress measure for isolation.

| Step | Change | Conflicted files vs v0.23 |
| --- | --- | --- |
| Start | — | 70 |
| 1 | Restored 58 upstream workflows exactly; removed the fork-only `main` guard and schedule removals (automation policy now lives in repository settings) — `02920b3cf` | 50 |
| 2 | Moved fork-added tests into sibling modules (`test_program_status_windows.py`, `test_os_env_launch.py`, `test_claude_native_fallbacks.py`); CI selectors updated — `b40becf3b` | 49 |
| 3 | `bridge.py`: upstream `shlex` quoting (`a8e63446f`), upstream hook construction with append-only Windows overrides (`e47acb505`; this seam is superseded by the registry, 2026-12-02), upstream mux argv shape (`ca3497414`); conflict blocks in `bridge.py` 14 → 8 | 49 |
| 4 | Runner/host/server upstream shape (`87c7e4d6c`, new `omnigent/host/runner_process_stop.py`); harness leaf modules (`ac3ac709e`, new `omnigent/inner/codex_windows_env.py`, `omnigent/inner/pi_windows_auth.py`, `omnigent/native/windows_tool_observer.py`); web fork edits outside upstream hunks (`eb4523f45`). Runner/host/server 19→9 (kept: `runner/_entry.py` 7, `runner/routing.py` 1, `cli.py` 1 shared lifecycle); harness leaf files 20→1 (`chatStore.ts`); `WorkspacePicker.tsx` 0 | 34 |

Every step is behavior-neutral: generated hook settings were compared byte-for-byte on both platforms, collected test IDs are unchanged, and owning test suites show the same pre-existing native-Windows failure sets before and after. Remaining `bridge.py` conflicts include shared-policy fixes (prompt-ready marker, relay token ownership, trust prompt) that should be kept or proposed upstream rather than hidden in a Windows leaf.

Evidence and reusable scripts: `D:\Develop\Source\OpenSource\_AI\Omnigent\_evidence\v023-isolation-preview-20261130` (`README.md`, `measure-conflicts.ps1` for the whole-tree dry merge, `show-conflict-hunks.ps1` for per-file 3-way hunks). The isolation work lives on the single checkout `D:\Develop\Source\OpenSource\_AI\Omnigent\omnigent` (branch `windows-parity/v0.20-isolation-p3-p5`, pushed to origin at `eb4523f45`; no other worktrees or local branches). Remaining conflicts after step 4 (34 files) include version/lock/pyproject files (`.pre-commit-config.yaml`, `pyproject.toml`, `uv.lock`, `omnigent/version.py`, `integrations/slack`, `sdks/python-client`, `sdks/ui` pyproject), which resolve by taking upstream and reapplying the real Windows pins, plus about 20 test files. The tooling is `measure-conflicts.ps1 -Label <X>` and `show-conflict-hunks.ps1 -Path <file>`.

Done: `windows-parity/v0.23-integration` was created and v0.23.0 merged with history (`0086c554b`). The Actions and remote-budget statements in this paragraph are superseded by the 2026-12-01 status above. Known integration risks: v0.23 changes the pane-liveness probe from `list-panes` to a `display-message` conditional format (psmux support unknown), and the Windows evaluate-policy hook drops the v0.23 relay-curl/policy cache (intentional parity; record it). (Superseded: GitHub Actions is enabled; see the 2026-12-01 status.)

## Gate 0 execution checkpoint (2026-11-02)

See [the Gate 0 review (archived)](archive/GATE-0-REVIEW-2026-11-02.md) for fresh source
verification, finite per-ID keep/defer decisions, actual test failures and
the approved same-v0.20 rehearsal. The user explicitly approved conservative
dispositions and **five additional coordinated remote rounds: 0/5 used**;
the earlier three used rounds remain historical. No new publication occurred.
Gate 0 remains open pending final reconciliation; F's complete census has
not started. #35 acceptance remains complete, not queued or repeated.

Focused current-plan tests: 128 passed / 2 macOS skips; separate auth/checkout
selection: 87 passed / 29 skipped / 2 failed. Electron local auth suite: 48
passed. Legitimate official pnpm discovery works, but the unchanged whole-web
formatter exits 1 on 1,469 checkout files. No test weakening, mass checkout
rewrite, security-policy change or excluded-file publication was performed.

## Resumed acceptance and organization planning (2026-11-01)

Resumed in the selected `omnigent-v020-isolation` worktree. Full HEAD and live
origin match `752eb023e82b40bb23b37d081c7e39b547815412`; the index is empty.
The three older excluded files and all local complete-plan documents were
reread/preserved. No commit, push, dispatch or rerun was performed. Budget
remains **3/5 reset rounds used, two left**; round 4 is not allocated.

Existing Fork **41340485909**, Lint **41340488144** and Integration
**41340490724** completed successfully at that full SHA. Actual desktop
pre-upload checking, CLI record/reverification, clean-wheel smoke install and
the disposable installer/uninstaller roundtrip succeeded. Downloaded evidence
is external in `v020-isolation-implementation-20261101/remote-752eb/`.

Independent read-only verification accepted the actual CLI manifest and desktop
ZIP at the same SHA. Desktop: **149,172,502 bytes**, SHA-256
`280f618bed909e020940bd5cc84068f1dbe365452ddd56783e318dcf32c2849c`;
ASAR version `0.20.0`, exact source SHA, build `dev`, main `src/main.js`.
The existing startup execution auditor accepted exactly **3 required cases**,
all executed with no skips/failures/errors. Broad raw XML contains **4,556
testcase records, 233 skips, no failures/errors**. This closes #35's round 3
automated artifact acceptance, not GUI, vendor, signing or production acceptance.

All other unchecked A–E items below remain unfinished. Gate 0 has not closed;
F's accepted-source freeze and complete census have not started. Historical
pause/status sections below retain their original evidence and completed
substeps, not current live Actions status. New contracts and follow-up batches
still need their applicable implementation/publication limits reconfirmed.

## Historical execution state: paused for new-session handover

The implementation session is **paused**, not hung or complete. No local worker
or foreground validation task remains active. Already dispatched GitHub Actions
may continue independently; do not cancel or redispatch them on session restart.
Read [the new-session handover (archived)](archive/WINDOWS-ISOLATION-HANDOVER-2026-11-01.md) before
resuming. The first step is source/worktree verification and then exact-SHA
round 3 result/artifact acceptance (#35), not repeating publication.

Completed planning (#24–26 in the chat checklist) remains complete. Pending
desktop acceptance is queued for resume; C #8, E #37 and packages F–I remain
unfinished. The checklist uses `not-started` for paused work because it has no
paused state; that does not erase already published work. Nothing is marked
complete merely to end the session. Local plan edits and this handover are
uncommitted; no extra publication round is allocated. Budget remains **3/5 used,
two remaining**. The latest status paragraphs below are snapshots, not live
claims about Actions after the handover was written.

### Mandatory carryover of unfinished work

The new session inherits **all unfinished A–E tasks and all planned F–I
tasks**, including partially completed items with completed audit/extraction
substeps. This is a continuation of the same plan, not a reset or replacement.
The checked completion of an audit does not close its unresolved correction,
security decision, publication or human acceptance. Preserve original IDs,
existing evidence, local exclusions, dependencies and the remaining allowance.

- [x] #35: actual round 3 desktop/CLI artifacts and source-matched test evidence
   accepted at 752eb023e as recorded above; no repeated publication.
- [ ] C #8: decide and verify executable-filename/argv/support/cleanup contract.
- [ ] #13/#14: review excluded Electron auth edits and actual discovery behavior;
   keep daemon/cache policy and required frontend gates unchanged.
- [ ] #16/#25: finish structured-encoding and distinct concurrency/privacy
   decisions; audit evidence is retained, no lock/ACL fix is implicitly complete.
- [ ] #27/#36: resolve legitimate pnpm/normal-hook reproducibility and record
   actual gates, not the earlier direct-tool substitute.
- [ ] Selective D #18–28, #1/#17/#32/#34 REVIEW and human/vendor limits: review
   the existing rows and outstanding acceptance, preserve sufficient seams/tests,
   record explicit keep/defer decisions rather than silently clearing them.
- [ ] E #37: select exact source/target and perform the bounded rehearsal and
   scorecard; do not implicitly integrate a new upstream release.
- [ ] Carry local plan/map/README/handover edits into a later reviewed package
   only when publication is justified and authorized; no status-only extra push.
- [ ] After Gate 0: execute F census, G all-point decisions, H approved batches,
   and I measured acceptance/handoff. These are planned, not already executed.

Projects #29–31 and other explicitly unapproved capabilities stay visible as
separate scope; carryover does not authorize them. On resume reconstruct the
chat checklist from this section and the handover, verify current evidence,
and mark only the task actually being worked on in progress. Nothing is dropped
because the session ended or the interface has no paused state.

## Current continuation: round 3 published; complete follow-up plan

On 2026-11-01, selected HEAD and live origin were reverified at
**`752eb023e82b40bb23b37d081c7e39b547815412`**, branch
`windows-parity/v0.20-isolation-p3-p5`. Normal commit and push hooks passed;
the desktop checker/gates and #22 test-only contracts are published. The
final pre-publication selection passed **184 tests in 8.28s**. Both flagged
runner test files were reread and have no working-tree diff against this HEAD.
Only the three older excluded launcher/Electron paths remained dirty; index
empty. **Active reset budget: 3/5 used, two remaining.**

Exact-SHA Lint **41340488144** and Integration **41340490724** passed. Fork
**41340485909** passed both preparation jobs and Linux compatibility; native
Windows was running at the latest read. New-SHA artifact acceptance
remains pending. Do not relabel earlier artifact checks as 752eb023e results.
No further push, dispatch, rerun or budget reset is part of this plan update.

The user requested a complete inventory and another simplification/separation
review **after the current plan finishes**. Packages F–I below extend the
existing map, original IDs 1–37 and A–E work rather than restart them. This
update authorizes planning, not implementation of newly discovered candidates.
Current publication acceptance can continue while the follow-up is planned.
This local plan/map update passed normal scoped hooks and **41 register and
workflow-preservation tests in 3.14s**; local documentation links resolve.
The strict v1 map still has 34 rows covering IDs 1–37. No census-tool/runtime
implementation, speculative schema change or separate manual registry was added.

## Historical round 2 acceptance and round 3 allocation

Latest HEAD and live origin were reverified at
**`0cc1d8063ce5d7b2ab5df67231b29ed481a09bc7`** in the selected worktree.
**Reset budget: 2/5 used, three remaining.** D #35 CLI checker and its
candidate-only record/reverify gates are published, with normal commit/push
hooks and all three older excluded files byte-identical through both hooks.
Exact-SHA Lint **41337208884** and Integration **41337239841** passed.
Fork **41337206027** completed successfully, including both preparation,
compatibility and artifact jobs. The downloaded CLI `BUNDLE-PROVENANCE.json`
independently matches live contents: three lockstep wheels, 13 files, the
actual empty core commit field and three selected Git fingerprints. Native
approval remains false/unsigned. CLI provenance acceptance is complete at
0cc1d8063, within its stated consistency limits. Raw startup JUnit has three
executed cases and no skips/failures/errors; broad Windows has 4,556 actual
records, 233 skips and no failures/errors.

The same-SHA desktop ZIP passes the new local checker: actual ASAR identity
is `0.20.0`, source 0cc1d8063 and dev; ZIP SHA-256
`50e4a1186c1795731a2bc7a30ab7aa3b9d16c2e2b7f4e87ddd0606f96ff9babc`
(149,172,508 bytes). This does not attribute the uncommitted desktop checker
to those Actions. Downloaded evidence stays outside the maintained tree.

The desktop follow-up is local and uncommitted: a separate stdlib ZIP/ASAR
checker inspects embedded name/version/source/dev/main identity, the packed
package's SHA-256 integrity and the exact ZIP digest. Candidate-only CI inserts
one check after the unchanged desktop build and before the unchanged upload;
the existing two-OS maintenance gate also selects unit and synthetic CLI tests.
Cheap sub-agents supplied the compatible fixtures/tests; coordinator verification
rejected stale research claims and used actual 836f308e ASAR bytes. The expanded
desktop/CLI/register/preservation selection passed 107 tests in 6.90s before
normal formatting closure, then **107 tests in 7.70s** after all scoped hooks
passed (`d35-desktop-post-hooks.xml`). A real historical 836f desktop check passed against
its own source SHA; no artifact was modified or relabelled as current.

Limits remain explicit: bounded metadata reads/counts do not make ZIP central
directory parsing, decompression or changing files hostile-input/race-safe.
ASAR metadata and same-artifact integrity are builder-authored consistency,
not whole-source binding, authentic signatures or GUI acceptance. A reproduced
empty packed main entry now refuses. D #36 cached pnpm is verified 11.15.1,
but the standard formatter gate remains unpassed; no preflight bypass, fake
shim, dependency install or broad checkout rewrite was attempted.

Reset round 3 is allocated for the verified desktop checker/tests/gate,
D #22 test-only protection and reconciled status records; not yet published.
The combined selection passed **184 tests in 8.59s** after normal ten-path
hooks. Publishing consumes one round, then fork/Lint/Integration validation
must verify the actual new SHA and desktop gate/artifacts. Two rounds will
remain; no main, signing, native-default, workflow policy or runtime change
is included. C #8, locking/privacy, excluded Electron edits, broad hooks and
E #37 remain open. Following sections retain historical checkpoints.

### D #22 selective contract protection while Actions run

The existing runner locator seam is sufficient; no production extraction or
transport policy change was made. The unchanged routing/transport/server
selection passed 33 tests in 1.00s. Two cheap sub-agents extended the nearest
scenarios for real httpx client reuse/separation, local and cached client close,
cache clearing, retained registry/WebSocket ownership and the queued
`RequestCancelFrame` reason/id with no duplicate frame on repeated stream close.
Router close delegation was already asserted and was not duplicated. These
are lifecycle assertions, not auth, real network or OS-transport acceptance.
The expanded routing/transport/server/registry selection passed 77 tests in
1.71s before final normalization; the combined post-hook selection passed
184 tests in 8.59s. Existing candidate two-OS maintenance
selection now includes the two owning files; frozen historical test groups
remain unchanged. Other #22 routing/auth/integration audits remain open.

## Historical reset round 1 acceptance

Correction checkpoint **`836f308e79f4231e8f9e2efe2aea70d7eabab69b`** is now
published with normal commit/push hooks and matching live origin. **Reset
allowance: 1/5 used, four remaining.** Fork **41333606690**, Lint
**41333609058** and Integration **41333611385** were verified at that exact
SHA and completed successfully. Both preparation jobs, focused Linux, native
Windows, CLI artifact and desktop artifact jobs passed. The ANSI transport,
real startup and identity audit gates passed. Downloaded startup JUnit has
three executed cases and no skips/failures/errors; broader Windows has 4,556
actual records, 233 skips and no failures/errors. C #15's complete clean-wheel
and cache/reinstall/sentinel-refusal/uninstall roundtrip passed remotely.

Read-only inspection of the downloaded CLI bundle verified three lockstep
wheels, 13 files, three source fingerprints against 836f308e's Git blobs, and
exact LF-normalized installer/uninstaller/helper bytes. Its actual core commit
field is empty; native resource remains unsigned and `release_approved=false`.
Desktop ASAR records version `0.20.0`, `omnigentSourceCommit=836f308e...` and
`omnigentBuild=dev`. ZIP SHA-256:
`3879e2977d74ca3409483b4236f8452f760df2acd23751c3686a0f7bc8112908`
(149,172,501 bytes). This is package consistency, not GUI, signing or production
acceptance. No provenance manifest was added to these downloaded artifacts.

D #35's current local suite passed 59 tests in 5.55s after the intervening-edit
recheck. The next coordinated package contains its separate checker, shared
synthetic fixture, unit/CLI tests, candidate-only record/reverify gates and
these reconciled status records. Round 2 is allocated, not yet consumed; it
will require normal hooks, exact-SHA fork/Lint/Integration results and the
actual uploaded provenance manifest. Desktop automation and broader hooks
remain separate. The paragraphs below preserve pre-publication evidence.

Pre-commit's stash restoration converted only the two excluded Electron
files' checkout line endings from CRLF to LF under the new attributes.
Reconstructed CRLF SHA-256 values matched their pre-commit hashes exactly;
all semantic content remained excluded. The launcher test was byte-identical.
No excluded changes were staged and no broad checkout rewrite was performed.

The user reset the remote allowance to **five fresh coordinated rounds**:
**0/5 used, five available** before this correction package's publication.
The three preceding rounds remain historical evidence, not the active cap.
Pushes, corrections, docs publication and validation rerun batches share this
ledger. No main promotion, production publication, signing/native-default
change, WSL, history rewriting or real-user installation/PATH test is included.

The selected worktree, branch, full HEAD and live origin were reverified at
`3c191b8bba11f7abcb585a7c613206c10f53edc1`; the index was empty and the
three older Electron/launcher files remained excluded. The reviewed next
checkpoint contains the C #11 Windows ASCII JSON/UTF-8 fixture correction,
explicit ANSI-mode CI control, D #36 scoped LF attributes and real checkout
test, preservation assertions, and current status pointers. Shared shell
decoding, POSIX transport, test pins and workflow triggers remain unchanged.

Fresh local verification: **74 passed, one actual symlink-privilege skip in
34.40s** with `PYTHONUTF8=0`. The real Unicode workspace search and both
plain/uv Unicode tool identities each passed exactly once. D #36's owning
checkout/map/workflow suite passed **42 tests in 15.84s**. These are separate
runs, not aggregate whole-suite acceptance.

Cached pnpm 11.15.1 was recovered, but its standard formatter invocation on
the disposable LF export attempted a dependency installation preflight and
failed before Prettier ran because the subprocess could not resolve pnpm.
No dependency installation completed. The prior direct Prettier check remains
valid scoped evidence; it is not the required pnpm gate. Web edits remain
excluded, and the maintained checkout is not mass-rewritten. D #36's checkout
contract is published and its two-OS CI gate passed; broader hook/setup
reproducibility remains open. Historical round 3's skipped artifacts remain
unsuccessful evidence; the later 836f308e roundtrip does not relabel them.

### Historical round 3 checkpoint

Published runtime/cache correction checkpoint:
`3c191b8bba11f7abcb585a7c613206c10f53edc1`. Normal commit and push hooks
passed; live origin matched. **3/5 remote rounds used, two remaining.**
At that exact SHA, Lint and Integration passed. Fork validation passed both
terminal preparation jobs and focused Linux, but native Windows failed its
new transport gate: 58 passed, 17 failed. Artifact jobs were consequently
skipped; the cache correction has no remote bundle acceptance yet.

The failures exposed two distinct ANSI-mode gaps: UTF-8 search JSON was decoded
through the helper's default codec, corrupting Unicode paths, and two Unicode
fixtures omitted explicit file encoding. Both reproduced locally with
`PYTHONUTF8=0`. The follow-up uses ASCII-escaped JSON only on Windows and
explicit UTF-8 fixture writes; generic shell decoding and POSIX output stay
unchanged. **72 tests passed in 33.48s** in ANSI mode, then **25 passed in
4.26s** after normal hooks. The candidate CI step explicitly disables UTF-8
mode and verifies it before the transport suite. These changes are local,
not part of round 3 and not yet pushed.

D #36 now has a local scoped LF checkout rule for formatter-managed web text
extensions, retaining binary AppIcon overrides. Representative LF Git blobs
were converted to CRLF by the system `core.autocrlf=true` setting. A real
disposable checkout failed before the rule and passed all three modes
(`true`, `input`, `false`) after it: **3 passed in 12.30s** before formatting.
No global Git configuration or existing checkout mass rewrite was performed.
The standard whole-web formatter check remains pending in an external
source-matched LF export; the current checkout's older CRLF files have not
been rewritten. Broad hook reproducibility is not claimed complete.

The external Git LF export contains 1,761 tracked web paths from the exact
published index, converted only through the candidate attributes. The installed
`prettier.CMD --check .` passed with unchanged arguments/configuration. The
required `pnpm exec prettier --check .` wrapper was unavailable after the shell
reset, so this is a direct-tool result, not that gate's pass. The disposable
clone's initial full checkout hit Windows path-length errors in unrelated
snapshot paths; only its web input closure was recovered and verified, not a
clean whole-repository checkout. Owning checkout/map/workflow tests subsequently
passed **42 tests in 16.40s**; normal hooks passed with the established
`PYTHONUTF8=1` environment. A separate ANSI-mode custom-lint run failed on an
existing implicit source reader, so broad ANSI hook compatibility remains open.

The three previously excluded Electron auth/launcher test files remain local.
Items 8 and 16/25's locking/privacy contract, D #35 and E #37 remain open.

### Historical round 2 checkpoint

Published B/C maintenance and item 15:
`15f11e64929bfeb65bab3513ba43ed73c6fcadba`, on the branch below. Normal commit
and push hooks passed; live origin matched. Existing remote allowance is
**2/5 rounds used, three remaining**. No second follow-up push or rerun has
been made. The 96ee paragraphs below describe the preceding checkpoints.

All six dispatched runs were verified at that full 15f SHA. Lint, Integration,
backend E2E, UI and nonpublishing Docker completed successfully. Fork
validation's Linux, native Windows and desktop artifact jobs completed
successfully. The CLI artifact installer roundtrip failed on newly generated
Python bytecode after receipt creation. Downloaded startup JUnit passed
the maintained identity audit: three executed, no skips/failures/errors.
CLI artifact roundtrip/provenance remain pending; this is not final acceptance.

### C item 15: artifact-discovered cache correction

At 15f, CLI smoke generated a new
`tools/omnigent/Lib/site-packages/omnigent/__pycache__/install_ledger.cpython-312.pyc`
after the receipt was recorded. The subsequent preflight correctly refused the
unrecorded item, preventing the intended reinstall/uninstall roundtrip. This
invalidates the earlier assumption that the installed inventory stays static.

The local correction derives optional `__pycache__` directories and exact
CPython 3.12 cache filenames (normal, opt-1 and opt-2) only from receipt-recorded
`.py` sources under this tool's site-packages. It does not allow arbitrary
cache contents, unrecorded module names, other interpreter tags, reparse points
or type changes. Cleanup uses the fully validated live inventory, with literal
file removal and bottom-up empty-directory deletion, never recursion. Receipts
are still accidental-collision guards, not hostile-writer/security proof.

Real `py_compile` generation after receipt creation and negative name/tag tests
pass with all owning installer suites: **107 passed in 204.59s** before final
formatting corrections. This R is local, not yet validated remotely. A new
coordinated correction/runtime checkpoint will use the next existing round,
not rerun or relabel the failed 15f artifact result.

### C items 11/12: local R corrections

Native Windows reproduced `pass_fds not supported on Windows` in the real
plain local-tool caller. The existing shared stdout protocol now covers local
Windows execution; POSIX fd 3 and srt/container command construction remain
unchanged. Real plain and uv subprocess tests pass, with uv offline, no-project,
no-sync, an existing interpreter and no dependency downloads. State, secret
stripping, cancellation, Unicode/debug output and transport selection are
covered by the owning suite. The shared stdout decoder now refuses logical
responses over 1 MiB; `communicate()` still buffers stdout/stderr in memory.
This decoder correction also applies to existing wrapper transports.

Search failed through the actual supplied Windows environment despite working
shell and direct-Python controls. The local Windows caller now reuses
`windows_python_argv` and `launch_command`, retaining isolated mode and explicit
UTF-8 for this JSON producer. A piped isolated-Python control proved cp1252
stdout/Unicode failure; console success was not valid pipe evidence. POSIX and
nonlocal environments retain the existing shell transport. Path separators are
normalized by the execution-side script only on Windows; POSIX backslash
filenames remain unchanged. Shared grants, cwd, query/glob semantics, search
limits and UTF-16 columns remain canonical.

Focused combined validation: **73 passed, one skipped in 35.22s**. The only skip
is a separate real no-follow symlink test after Windows error 1314; all 15
existing query/glob scenarios execute without that privilege requirement.
Normal scoped hooks passed. The supplied-environment fixture was subsequently
changed to close only its owned helper. Post-cleanup validation, including a
representative filesystem caller and the B register/boundary suites:
**125 passed, one skipped in 41.37s**, with no helper-reaping report. Normal
scoped hooks passed again. These are separate run counts, not an aggregate.
These runtime/test edits are local and uncommitted, not part of 15f CI.

Final combined runtime, register, boundary and workflow-preservation checks:
**147 passed, one skipped in 40.20s**; normal hooks including Pyrefly and YAML
passed. The exact-branch CI additions require real Windows search/plain/uv
identities to execute successfully and retain a separate POSIX transport gate.
No triggers, permissions, shared pins or existing test commands were changed.
This is the next local checkpoint, not a new remote result.

### C item 8: contract inventory, not runtime completion

Actual filename consumers include ACP, Goose, Qwen, Kimi and Pi subprocess
paths, Codex worker/catalog preparation and Claude's explicitly configured SDK
path. Codex's consumer calls are in `codex_executor.py` at
`prepare_codex_catalog_probe` and `prepare_codex_worker`; a delegate's claim
that no callers existed was rejected against the current absolute source.
Claude's implicit tight wrapper is Linux-only; this does not prove all explicit
SDK paths skip Windows. psmux's launch override does not call the shared base
launcher's factory. Per-consumer runtime support and cleanup remain to verify.

Default `.cmd %*` cannot preserve unrestricted percent/ampersand argv. Keep
`create_exec_launcher(...)->str`, policy and native/signing defaults unchanged.
A pure rendering extraction would preserve that defect. Selecting a restricted
filename contract, migrating consumers to an explicit launch description, or
adopting a separately approved native distribution is a contract decision,
not an implicit permission to change the API or enable unsigned native defaults.
Item 8 remains open; items 16/25 and packages D/E are not complete.

### C items 16/25: bounded auth audit

`cli_auth._write_tokens_file` writes UTF-8 but its three JSON readers have no
explicit encoding. A synthetic non-ASCII user-id roundtrip proved the current
writer's JSON is entirely ASCII (`ensure_ascii=True`), so that mismatch alone
does not prove a decoding bug. No token-format or encoding change was made.

A disposable two-process check held `cli_auth._token_file_lock` in the parent;
the child announced readiness and entered its own lock before the parent
released it. Native Windows serialization is therefore absent in this tested
fallback. No real credentials, user state or network exchange was accessed.
This proves lock non-exclusion, not a duplicate-refresh result or lost update.
The existing synthetic token roundtrip passed separately.

Before a locking R package, define lock acquisition/failure/release semantics,
test simultaneous synthetic refresh exchanges and ordinary writers, and audit
Windows ACL privacy separately from POSIX mode bits. Shared token formats,
refresh recheck, refusal and credential provenance must remain canonical.
No lock/ACL implementation or security guarantee is claimed here.

## Goal and source

Reduce Windows-specific mechanics in frequently changing upstream owners and
reduce the work required to integrate the next exact stable release. Preserve
shared application policy; more leaf files alone do not demonstrate success.

- Worktree: `D:\Develop\Source\OpenSource\_AI\Omnigent\omnigent-v020-isolation`.
- Branch: `windows-parity/v0.20-isolation-p3-p5`.
- Latest published basis: `752eb023e82b40bb23b37d081c7e39b547815412`.
- Original extraction basis: `e1714c416d2608f7bfd5bf4ea93ee81b108d7311`.
- Validated v0.20 integration: `a67684ae0fc2299c8efc2e5f37824c71c8f044a6`.
- Exact upstream v0.20: `bfd8ab5624e34aa72c01fb451e11c2a0e1aae3ee`.

Implementation was requested on 2026-11-01. Packages A/B and C #11/#12/#15
are published; Windows/cache acceptance passed at 836f308e after the distinct
round 3 failure. The C #11 ANSI follow-up and D #36 checkout contract are
published and remotely validated. D #35 CLI manifest acceptance passed at
0cc1d8063; its desktop follow-up and #22 tests are published at 752eb023e,
whose artifact acceptance remains pending. Local #13 Electron files
and the #8 safe-launcher test remain excluded; they are not implicitly
authorized for this publication. Older dated paragraphs describe their
original checkpoints, not the current source or renewed allowance.

## Boundary rules

Shared upstream owners retain composer/parser/readiness, queue and lifecycle,
status arbitration, auth/grants, sandbox policy, configuration and tool
protocols. Windows leaves contain argv, encoding, Win32 process/filesystem
mechanics, mux dialect and discovery. Caller facades and injection owners stay
stable; independently installable SDKs must not acquire core dependencies.

Classify work explicitly: **A** audit/verification, **E** neutral extraction,
**R** observable reconciliation, **F** new capability. Reproduce defects before
R; do not conceal behavior changes inside E. Captured grids are not raw control
streams; Job Objects do not establish filesystem/network isolation.

## Original integration points

P0 closes the trusted checkpoint; P1 offers the best maintenance or safety
payback; P2 maintains/selectively refines seams; P3 is separate support work.

| ID | Point / owner | Current status and next action |
| --- | --- | --- |
| 1 | Source, owner map, semantic closeout | P0 checkpoint validated locally; current pointers and roadmap reconciled. Historical REVIEW and human acceptance remain open. |
| 2 | Claude OSC/status capability | Audit and separately approved relay/liveness R published. P0: validate the real startup gate, not a full ConPTY claim. |
| 3 | Mux dialect / `native/mux.py`, psmux | Audit and targeted buffer routing complete. P2: maintain actual-version operations and unknown exit-status contract. |
| 4 | Release inputs / CI reader | Published. Extend with #33; preserve historical refs and fixtures. |
| 5 | AST test/decorator ownership | Published. Extend with #34; qualified-owner hardening only if a real collision warrants it. |
| 6 | Wheel verification and bundle assembly | Published. Extend provenance with #35; preserve layout, digests and CRLF contracts. |
| 7 | Workspace paths / `hostPaths.ts` | Published; preserve facades, drive/POSIX/tilde behavior. UNC changes remain separate. |
| 8 | Batch launcher / `inner/sandbox.py` | Safe subset test local; actual percent expansion and ampersand splitting reproduced. P1: decide filename-consumer contract before R/E. |
| 9 | Pi Windows argv / `pi_windows.py` | Published; preserve package allowlist, containment, worker PATH and fallback. |
| 10 | Popup / `native/windows_cost_popup.py` | Published; encoding mechanics only, shared approval/dismissal lifecycle retained. |
| 11 | Content search / supplied environment | Published and remotely validated, including explicit ANSI control at 836f308e. Supplied-environment argv seam preserves shared grants, bounds and result shape. |
| 12 | Local tools / `tools/local.py`, `_runner.py` | Published and remotely validated; Windows reuses stdout, POSIX fd 3 remains. Secrets/state/cancellation retained; logical response cap is not bounded `communicate()` memory. |
| 13 | Auth/state paths / Electron CLI | Auth-only DATA_DIR correction local; daemon/cache unchanged. P0: validate checkpoint; later migration needs its own contract. |
| 14 | Desktop CLI discovery/update/cache | P2: minimal-PATH reproduction first; isolate enumeration, not shared precedence or update policy. |
| 15 | Installer/uninstaller ownership | Published helper/callers/cache correction; source-matched clean-wheel/cache/reinstall/refusal/uninstall and UV restoration roundtrip passed at 836f308e. Receipt limits remain; `scripts/install_oss.ps1` is unchanged and outside this fix. |
| 16 | Structured encoding | P1/P2: audit UTF-8 producer/reader pairs; do not globally reinterpret terminal/vendor output. |
| 17 | Test reachability / skip inventory | Three real post-psmux cases executed and audited at 836f308e, no skips. Desktop auth edits remain local; broader reachability is not automatically complete. |
| 18 | Terminal backend/registry/launch preparation | Existing seam sufficient. P2: protect caller arguments, environment and failure cleanup; no second launch framework. |
| 19 | Shell/vendor CLI/native environment/hooks | P2: actual-shell/version fixtures and kwargs; keep shared hooks/readiness policy. |
| 20 | Owned shutdown/process replacement | P1/P2: ownership, creation-time and grace contracts; distinguish Stop, Interrupt and Quit. |
| 21 | Capture/control/WebSocket/attach | P2: capability, resize, reconnect and read-only agreement; raw support belongs to #29. |
| 22 | Runner transport locator/endpoints | Existing seam sufficient. Test-only cache/client-close/cancel assertions and candidate two-OS gate published at 752eb023e; actual HTTP/WS/auth acceptance and other routing audits remain separate. |
| 23 | Host listing/worktrees/filesystem/probes | P2: drive/UNC/reparse/containment matrices; keep traversal and grants shared. |
| 24 | Attachment handles/DACL/aliases/collisions | P1 safety/P2 maintenance: verify fixed-volume/UNC refusal coverage, retain private alias tests; vendor reads separate. |
| 25 | Credential privacy/locking/provenance/TLS | P1 audit: disposable concurrency and Windows privacy facts before R; preserve formats and trust domains. |
| 26 | Sandbox capabilities/parser/Job Objects | P2: explicit refusal and best-effort inventory; #8, #30 and #31 stay distinct. |
| 27 | Packaging/dependencies/toolchains/hooks | P1/P2: canonical groups, lockstep SDKs and reproducible setup; #36 extends ergonomics. |
| 28 | Electron identity/ZIP/updater/origin/CORS | P2: shared security dependencies and source/build identity; dev ZIP is not production acceptance. |
| 29 | ConPTY OSC/raw/repaint parity | P3: separate capability specification and real acceptance. |
| 30 | Hardened sandbox/trust/handle-safe deletion | P3: separate threat model and adversarial verification; receipts are insufficient. |
| 31 | Signed/native-default/ARM64/service/self-contained distribution | P3: split into separately selected product projects; not isolation prerequisites. |

## Additional maintenance deliverables

| ID | Priority / effort | Deliverable and next-release benefit |
| --- | --- | --- |
| 32 | P1 / medium | One current owner register and rename-aware cumulative fork/target delta report. Cover general fixes too; suggest review, never automatically DROP or close REVIEW. |
| 33 | P1 / medium | Versioned exact-release execution profile extending #4. Stage before baseline checkout; obtain candidate SHA from the actual run. Workflow still owns eligibility/permissions/publishing. |
| 34 | P1 / medium | Focused boundary/facade and collected-versus-executed contract checks extending #5/#17. Required skipped or deselected cases must fail meaningfully. |
| 35 | P2 / small–medium | Bundle provenance checked against actual wheel/resource/package data. Not signing, trust or installer ownership. |
| 36 | P1/P2 / small–medium | Scoped native checkout/hook reproducibility. Inspect normalization separately; no whole-tree rewrite or formatter bypass. |
| 37 | P1 / medium | Same-target integration rehearsal and scorecard: shared Windows hunks, reconciliation paths, repeated pins, contract drift and upstream-covered delta retirement. |

Prefer extending existing ledgers/helpers over duplicate hand-maintained
registries or generic platform frameworks. Historical fixtures stay immutable.

## Implementation packages and progress

Update this table and the chat checklist after each major step, naming the
original IDs, evidence, publication state and next work.

| Package | Scope | State |
| --- | --- | --- |
| A | Preflight; #1/#13/#17 closeout and existing #8 safe regression | Validated locally; current source/owner records reconciled and local test reachability corrections recorded. The prior 96ee results and follow-up work remain distinct. |
| B | #32 → #33/#34, then package validation | Published at 15f11e with normal hooks and integrated CI; maintenance and executed-startup gates passed again at 836f308e. Historical local suite counts remain separate; broader contracts remain review work. |
| C | #15 ownership and #11/#12 transports; #8 separate | Published at 3c191, ANSI correction at 836f308e; transport and actual cache/reinstall/refusal/uninstall acceptance passed at 836f308e. #8 API and #16/#25 locking/privacy changes are not implemented. |
| D | Evidence-based #14/#18–28 refinements and #35/#36 | #36 published at 836f308e; pnpm wrapper/broad hooks open. #35 CLI accepted at 0cc1d8063; desktop checker/gate and #22 tests published at 752eb023e, artifact acceptance pending. Other gaps remain selective. |
| E | #37 rehearsal/scorecard and justified upstream-covered retirement | Not started; needs a selected exact target and validated basis. |
| F | Complete post-plan Windows integration census | Planned here; begin after A–E closeout gate, extend #32/#34 without a second manual register. |
| G | Evidence-based simplify/separate review | Planned; review every F point and rank candidates, including keep/delete/upstream decisions. |
| H | Approved small implementation batches | Planned; only selected G candidates, classify E/R/F separately and obtain applicable limits. |
| I | Measured acceptance and recurring maintenance | Planned; repeat scorecard/rehearsal and hand over a source-matched inventory. |
| Publication | Local commits/push/Actions limits | Reset round 3 published at 752eb023e; Lint/Integration and preparation passed, fork/artifacts pending. Three rounds used, two remain; no follow-up publication allocated. |

Dependency order: A first, then B. #33 and #34 can proceed independently once
#32 defines the map. C can progress independently after A; separate topics and
behavior decisions. D is selective. E measures the relevant completed work.
One owner edits workflow policy; shared index, terminal and native tests are
serialized. Disjoint analysis and file scopes may be delegated economically.

### Installer contract (#15)

The helper preflights absolute local paths, protected roots and detected
reparse points before uv/winget, PATH or filesystem side effects. Install accepts
fresh/empty or coherently receipted prefixes; it refuses nonempty receipt-free
prefixes without implicit adoption. Uninstall removes only validated inventoried
ordinary files and empty directories, never the entire supplied prefix
recursively. Unexpected content stops. Missing uninstall targets are no-ops.
UV tool variables and installer TLS state are restored after uv calls.

A genuine local three-wheel probe inventoried 1,799 uv entries without detected
reparse points; the complete source-matched CI bundle roundtrip passed at
836f308e. Stop if a future actual uv layout requires unsupported reparse
traversal. Receipts guard accidental collisions, not malicious concurrent
writers or proof of race-free deletion (#30). If a fresh install fails before
receipt creation, any partial prefix is left for manual review; use a fresh
prefix rather than automatic cleanup. During uninstall, uv failure preserves
the receipt and PATH but cannot roll back changes uv may already have made to
its tool environment. `scripts/install_oss.ps1` is unchanged and outside item
15.

### Launcher contract (#8)

Inventory real executable-filename consumers before changing `.cmd` forwarding.
Exact argv may require a support/API decision. Preserve existing native/signing
defaults until explicitly reviewed; pure rendering extraction alone would keep
the reproduced percent/ampersand defects.

### Artifact consistency (#35), implementation and acceptance boundaries

`verify-windows-bundle-provenance.py` is a separate stdlib checker, not an
assembler rewrite. It inspects one of each lockstep package's actual METADATA,
checks filename/version agreement, inspects the core's literal embedded
`COMMIT_SHA` without importing artifact code, and matches native resource
bytes to the existing manifest digest. It records sizes and SHA-256 values
for all bundle files except its own `BUNDLE-PROVENANCE.json`, retaining unsigned
and `release_approved=false` status without approving it. Additional nonlockstep
wheels remain permitted if their metadata and filename agree.

The candidate-only workflow records after assembly and independently compares
the live bundle after the installer roundtrip, before upload. The existing
assembler/template/checksum bytes and upstream eligibility remain unchanged.
Synthetic unit and CLI e2e tests cover identity mismatch, missing SDKs, stale
checksums, altered/extra files, malformed/duplicate metadata and size refusals.
The checker refuses detected links and bounds inventory count/member reads;
ZIP parsing and filesystem enumeration are not hostile-input or race-proof
security. The embedded source field remains builder-authored consistency
metadata, not signed attestation of source contents. A real historical 96ee
wheel contained an empty `COMMIT_SHA`, consistent with the documented no-Git
build fallback. Empty fields require three selected maintained modules to
match actual Git blobs at the requested full SHA, normalizing only CRLF to
LF; the manifest records the empty field and each fingerprint explicitly.
A nonempty wrong SHA still refuses. These selected fingerprints are not a
whole-source binding. Desktop ASAR consistency remains follow-up scope.

Final fingerprint/unit/CLI/register/preservation validation passed **59 tests
in 5.85s** after normal hooks. Read-only inspection of the actual historical
96ee three-wheel bundle passed against its own Git SHA: 12 files and three
module fingerprints, with its empty embedded commit recorded in the result.
No historical manifest was written and no evidence was relabelled as current.
The continuation recheck passed 59 tests in 5.55s. The same read-only checker
also inspected the actual 836f308e bundle against its Git SHA: three wheels,
13 files and three fingerprints. These local inspections do not prove that
the checker ran remotely or that a provenance record was uploaded.

Do not attribute the checker or manifest to the completed 836f308e Actions or
historical bundles. It was subsequently published at 0cc1d8063; exact-SHA
remote manifest acceptance passed against the actual downloaded record and
contents. Desktop follow-up is published at 752eb023e; its new-SHA artifact
gate and downloaded ZIP still need acceptance.

## Complete follow-up: inventory, simplify, separate, measure

### Objective and success criteria

The goal is the smallest maintainable Windows delta in upstream-changing
owners, not the largest number of Windows modules. Shared application policy
stays upstream-owned; OS mechanics use narrow existing leaves and stable
facades. Prefer removing an obsolete fork hunk or upstreaming a portable
correction over relocating portable policy into a Windows-only layer.

The follow-up succeeds when every discovered Windows-sensitive point has a
reviewed owner, consumer contract, disposition, test/evidence link and support
limit, and selected changes demonstrably reduce shared reconciliation work
without losing behavior. Unsupported or deliberately retained points count
as reviewed only with a reason and owner; they do not become supported.

### Gate 0: finish or explicitly disposition the current A–E plan

Do not call the current plan finished merely because selected Actions pass.
Close finite work, or explicitly record a maintainer-approved defer/keep with
its reason, owner and reopening condition. No blanket closure of REVIEW rows.

| Remaining item | Required completion or explicit disposition |
| --- | --- |
| #35 / publication | Automated round 3 acceptance complete at 752eb023e: actual desktop gate/ZIP, CLI manifest/roundtrip and raw startup/broad evidence verified. Keep GUI/signing acceptance separate. |
| #8 launcher | Verify all executable-filename consumers and support/cleanup contract; decide restricted forwarding, a reviewed launch-description migration, or a separately authorized native distribution. Pure E cannot fix `%*`. |
| #13 / #14 Electron | Preserve local auth-only edits until reviewed and validated with the required whole-web pnpm gate. Reproduce discovery under an actual minimal-PATH launch before changing precedence. No implicit state/cache migration. |
| #16 / #25 | Classify structured producer/reader pairs and lock purposes. Windows non-exclusion is proved, but refresh/lost-update and ACL claims require separate synthetic causal evidence and a decided contract. Audit complete is not fix complete. |
| #36 / #27 | Reproduce normal checkout/setup/hooks using legitimate tool discovery and frozen dependencies. Direct Prettier is not the literal pnpm gate; no fake shim, preflight bypass or broad checkout rewrite. |
| Other selective D points | Record nearest existing coverage and either a justified maintain decision or a concrete gap. Do not refactor every existing leaf. |
| E / #37 | Freeze exact source/target and execute a bounded comparable rehearsal/scorecard. A same-v0.20 characterization is an option, not an implicit next-release merge; any different target must be selected by exact tag/SHA. |

Items #29–31 remain separate capability, security and distribution projects.
They are not prerequisites for finishing maintenance isolation. User/vendor
acceptance not performed stays explicit rather than blocking all documentation
or being inferred from unit tests. After the gate, freeze the accepted source
SHA for F; if deferred items are later changed, refresh affected census rows.

### F: complete integration census, extending #32 and #34

**F1 — Freeze scope and provenance.** Record full accepted fork SHA, current
exact upstream stable SHA, previous upstream SHA, actual merge base, tracked
tree, local exclusions and test/artifact/toolchain identities. Read from Git
blobs or a clean owned checkout; never mix excluded worktree edits into a
published-source census. No real credentials, installations or foreign state.

**F2 — Discover through independent views, then reconcile their union.**

1. Existing 34 boundary rows, original 31 points, additions #32–37, historical
   release/P0 ledgers, tests, maintained support docs and contributor recipes.
2. All tracked files by domain, not only names containing `windows` or code
   containing `IS_WINDOWS`. Include platform dispatch, Win32/ctypes flags,
   POSIX-only facilities, default codecs, file locking, path/environment case,
   shell/executable assumptions, optional imports and explicit refusals.
3. Actual consumers: imports, calls, facades/reexports, injection targets,
   subprocess/CLI construction, configured or string-based loading and bridge
   protocols. Static parsing is a discovery aid, not dynamic reachability proof.
4. Current exact-stable-to-fork residual and historical cumulative fork delta,
   including renames, deleted/moved symbols, mixed portable fixes, test-only
   portability, scripts/build/workflow changes and clean merge resolutions.
5. Collection versus execution, skips, optional prerequisites, native boundary
   scenarios and relevant manual/vendor flows. Green tests prove only their
   selected behavior, not discovery completeness.

Keep both diff views: at the planning snapshot 752eb023e, previous-stable
d43340fe → fork has **1,596 changed paths**, including imported upstream;
current stable bfd8ab56 → fork has **453 residual paths**, not automatically
Windows-only. A read-only prefix/equal comparison with the map finds 155 and
146 mapped paths respectively, leaving 1,441 and 307 for review. These counts
are path triage, not missing features or defect totals. A lexical/name scan
found **261 candidates among 6,938 tracked paths**; markers can miss indirect
assumptions and produce false positives. Freeze/rerun these counts after Gate 0.

**F3 — Cover every domain.**

| Census domain | Original IDs / required boundary questions |
| --- | --- |
| Platform/process primitives and lifecycle | #18–20, #26: argv, shell consumer, env, groups/signals/creation identity, ownership, cancellation, failure cleanup and replacements. |
| Every current harness and vendor entry path | #8–12, #19: SDK/subprocess/native scope, versioned hooks, worker/catalog probes, executables, auth/MCP/bridge transport. Do not restore old harness paths. |
| Terminal/mux/capture/control/browser attachment | #2/#3/#17/#18/#21/#29: dialect, status unknowns, raw versus grid, resize/reconnect/read-only/auth and backend capabilities. |
| Runner/host/server/runtime | #11/#12/#20/#22/#23: supplied execution platform, local versus remote environments, TCP/UDS/WS, cache and close ownership, daemon records/worktree registry and service refusals. |
| CLI/onboarding/REPL/config/data/logs | #13/#14/#16/#23/#25/#27: overrides, migration and precedence, encoding and locking, environment provenance and launch-time behavior. |
| Auth/credentials/refresh/trust/privacy | #13/#16/#25: formats, atomic writes, lock purposes, ACL trust domains, fallback/refusals, TLS; no real secrets or unauthorized network. |
| Filesystem/worktrees/attachments | #7/#23/#24/#30: drive/UNC/ADS/case/reparse, containment, aliases, handle ownership, collision cleanup and vendor read support. |
| Web/Electron/editors/independent SDKs | #7/#13/#14/#20/#28: paths, discovery/update policy, quit, origin/CORS, package boundaries; SDKs must not acquire core-only dependencies. |
| Install/uninstall/build/distribution | #6/#15/#27/#28/#31/#35: both bundle and `install_oss` families, shell templates, compiled launcher source, assets, resource metadata, wheels/ZIPs and actual uv layouts. |
| CI/developer/deployment/docs/tests | #1/#4/#5/#17/#27/#32–37: just/hooks, toolchains/markers, all applicable scripts/deploy recipes, fixtures, support claims and source-matched reachability. |

**F4 — Record one point per meaningful contract, not one marker per line.**
Use the existing map as canonical owner data and extend its rows only where
needed. Plan an explicit versioned extension for symbol/consumer detail;
the current v1 validator accepts fixed fields/IDs 1–37, so do not insert new
fields/IDs and silently break it. Keep v1/historical fixture compatibility
tests, and keep workflow policy outside the register. Packages F1–I are work
steps, not new IDs pretending to be inventoried integration points.

Each detailed point should record: stable point key; existing roadmap IDs;
source SHA/path/symbol and old/moved path; host versus execution platform;
entry points/callers and public/injection contract; shared-policy owner versus
OS-mechanics owner; files/imports/env/dependencies; supported fallback/refusal;
existing tests, actual execution/skips and manual limits; classification A/E/R/F;
decision/evidence/risk; result SHA and unresolved/reopening condition.
Keep provenance per field where evidence differs. Generate source-qualified
reports/scorecards from canonical data, not a second manual inventory database.

**F5 — Completeness gate.** Every tracked domain is reviewed or explicitly
excluded with a rationale; every discovered candidate is mapped/classified or
has a named unresolved owner; every residual fork-delta path is dispositioned,
including portable/non-Windows and generated/documentation changes. Review both
ends of renames and discovered consumer chains, including intentional orphans.
Check advertised support against code and reachable tests. A reviewer repeats
an independent discovery view and resolves omissions. Zero unexplained items
is the gate; zero markers, zero skips or zero Windows branches is not.

### G: review every point and rank simplification candidates

For each F point choose and justify: **keep existing seam**, **neutral extract**,
**consolidate repeated mechanics**, **upstream portable change**, **remove
upstream-covered/obsolete delta**, **correct separately**, or **defer/project**.
Maintain these point decisions separately from semantic release-ledger actions
`REPLAY`, `RECONCILE`, `DROP-UPSTREAM-COVERS`, `DROP-OBSOLETE`, `REVIEW`.
Every drop requires actual target code and contract/test evidence; a same path,
matching marker or old green run is insufficient.

Rank by shared-owner churn/overlap across exact releases, repeated mechanics,
manual reconciliation cost and safety benefit, against API/policy coupling,
verification effort and support risk. Record evidence and uncertainty; do not
rank by leaf count or speculative time saved. Apply these decision rules:

- Keep a good existing seam; prefer a thin stable facade over a new registry,
  generic Windows application framework or common Python/JS runtime dependency.
- Extract only OS mechanisms with explicit caller inputs. Shared readiness,
  grants, auth/trust, lifecycle, traversal, protocol and update policy stay shared.
- Resolve unsafe/ambiguous contracts before extraction. E preserves observable
  behavior; encoding/fallback/API changes may be R even when only a few lines.
- Do not consolidate daemon liveness, registry/cache exclusion and token refresh
  locks merely because all mention `fcntl`; compare lifetime and trust domains.
- Portable producer/reader or helper corrections may belong upstream, not in a
  Windows leaf. Delete only after exact-target coverage and callers are proved.

**Preliminary review seeds — not a complete census or approved changes:**

| Seed / IDs | Verified current anchors and next decision |
| --- | --- |
| Launch/shutdown chains / #18–20/#26 | `_proc.spawn_kwargs`, `_windows_shutdown.send_ctrl_break`, shutdown scopes and CLI callers: trace ownership first; retain distinct signaling/creation-time contracts. |
| Vendor shell/environment preparation / #9/#19 | `runner/native/windows_env.py::psmux_claude_env_unset`, Claude/Codex executable preferences and `windows_powershell.py::prepare_native_powershell_env`: enumerate actual callers and consumer shells before considering consolidation. |
| Data/config/log ownership / #13/#16/#23 | `process_logging.data_dir`/`logs_root`, CLI migration, host/server path resolvers and REPL logs: compare precedence and lifetime; do not merge daemon/cache/config locations by assumption. |
| Lock families / #20/#23/#25 | `host/daemon_lifecycle.py::record_flock_is_held`/`write_daemon_record`, runtime `_git_common_dir` and token locks: compare liveness, exclusion, rewrite-in-place and crash semantics using disposable tests. |
| Structured text and state / #16/#25 | `server/admin_list.py::resolve_data_dir`/`MtimeCachedIdentitySet`, onboarding `_STATE_PATH` and auth writers/readers: confirm formats/legacy encodings before R; implicit encoding alone is not a proved bug. |
| Developer/installer/tooling duplication / #6/#15/#27/#35/#36 | Inventory scripts, compiled launcher/build inputs and CI/test helpers; reuse only identical mechanisms, preserve installer ownership and workflow eligibility policies. |

Output a ranked shortlist with exact owned paths/symbols, before/after boundary,
preserved API/behavior, A/E/R/F classification, dependencies, tests, measurable
benefit, risk, rollback and approval needed. Include explicit maintain/no-change
decisions for well-separated areas. Do not promise that every seed warrants E.

### G organization/naming review and H/I guide deliverables

Explicitly review organization of Windows mechanics into cohesive directories
and descriptive filenames, using F's complete census rather than a blanket
move of every Windows-sensitive file. This extends #32/#34 and F–I; it does
not replace unfinished A–E items or introduce new integration point IDs.

- F records existing path/symbol, all consumers, canonical policy owner,
   platform leaf, tests and support limits. Retain the current canonical map;
   detailed inventory needs its planned compatible versioned extension, not
   another hand-maintained registry.
- G proposes a per-domain layout and naming convention, preferring existing
   cohesive directories. For every proposed move/rename record old/new paths,
   preserved imports/facades and injection targets, packaging/CLI/workflow
   references, measurable maintenance benefit, verification, rollback and
   approval. Explicit no-move decisions are valid. Do not create one cross-stack
   Windows directory or relocate shared auth/lifecycle/protocol/update policy.
- H performs only reviewed small neutral move/extraction batches, separately
   attributed from portability corrections or new contracts. Preserve public
   entrypoints and independently installable SDKs; check both Windows and POSIX
   consumers and packaged contents. No big-bang directory reshuffle.
- I delivers a maintained `docs/windows/WINDOWS-INTEGRATION-GUIDE.md`, linked
   from the existing README, explaining directory/filename conventions, shared
   versus Windows ownership, entrypoints/facades, supported fallbacks, tests,
   exact-stable integration steps, inventory refresh and rollback. Link a
   source-qualified inventory generated from canonical data, including original
   IDs, owners, integration points/consumers, decisions and unresolved limits.

Guide/inventory completeness and reference/import/package preservation are
acceptance criteria. More directories, renamed files or Windows modules alone
do not prove reduced release-maintenance cost. Layout and implementation remain
gated by Gate 0, the census/review and applicable fresh scope/budget approval.

### H: implement only approved, finite simplification packages

Choose the highest evidenced low-risk candidates; do not implement the entire
census in one refactor. Start with neutral mechanics or proved upstream-covered
retirement, then separate R packages after their contracts/reproducers. New
capabilities require separate scope. Use attributable topic commits; preserve
public facades and real test injection owners. Obtain fresh applicable local,
commit/push/Actions/validation limits before work outside the current allowance.

Delegate independent inventories/mechanical tests to the requested cheap model;
the coordinator owns ambiguous API/policy choices and final reconciliation.
Supply exact source/paths/evidence limits, require actual identity and inspect
diffs. Serialize index/native resource work. No global settings, history rewrite,
main promotion, production/signing/native-default/WSL or foreign-state changes.

For each batch: baseline tests/reproducer → minimal change → nearest unit tests
→ genuine component/CLI/browser e2e where the feature/boundary needs it → normal
hooks → exact-SHA Windows/POSIX checks → affected artifacts/manual acceptance.
Reuse sufficient existing scenarios/fixtures. Keep failed attempts/skips honest;
static imports and facade presence do not prove dynamic callers/signatures.
Record point disposition/result SHA immediately after each major step in the
map, roadmap, generated report and chat plan. Roll back with a normal revert
if needed; never rewrite published history or delete unowned runtime state.

### I: prove maintainability, then make the inventory repeatable

Before/after scorecard at fixed source/target/input closures:

| Metric | Desired evidence, not a fabricated target |
| --- | --- |
| Windows mechanics in shared hot owners | Fewer touched shared paths/symbols/hunks and simpler caller branches; moving the same policy elsewhere does not count. |
| Upstream overlap and reconciliation | Changed/moved consumer contracts and resolutions per exact stable pair; track real review effort separately from synthetic conflict counts. |
| Repetition and retirement | Repeated argv/encoding/process/CI mechanisms removed and proved upstream-covered fork hunks retired; retain distinct policies. |
| Boundary stability | Preserved facades/injection owners, forbidden dependency/cycle checks and independently installable SDK tests. |
| Inventory/validation coverage | Discovered/mapped/unresolved point and path totals; actual required execution/skips, support limits and open decisions. |
| Release maintenance burden | Pins maintained through existing profiles, normal hooks, source-matched artifacts and fewer manual special cases; no universal timing-savings claim. |

Repeat #37's bounded rehearsal against the same exact target/input closure
where comparable; use an owned disposable checkout only with permission. A
future stable integration needs its own selected tag/SHA and allowance. Reject
or revise extractions that add coupling without evidence of reduced burden.

Final handover: accepted full SHA/refs, current canonical map and generated
census, decisions including keep/defer/drop evidence, executed tests/skips,
artifact consistency and human/vendor limits, scorecard, rollback and next
remaining priorities. Per future release, refresh the residual/cumulative diff,
rediscover changed/new callers and audit clean merges; periodically repeat the
full census so non-marker Windows assumptions cannot disappear from review.

**Execution order:** current A–E closeout → F inventory → G reviewed shortlist
→ H approved batches → I measurement/acceptance. F–I planning can occur while
current Actions run, but only preparatory plan design is concurrent. F1's
accepted-source freeze and F2–F5's complete census start after Gate 0 closes;
the selective planning probes above are not that census. Execution does not
bypass the closeout or permission gate.

## Verification and acceptance

1. Reverify selected root, full SHA, dirty paths, live origin, interpreter and
   import root before execution. Preserve foreign worktrees/state.
2. E: compare independent fixture bytes, argv, exports, injection owners, test
   nodes and shared POSIX behavior. Test the caller as well as the leaf.
3. R: disposable before/after execution for argv, supplied environments, auth,
   installer refusal/environment restoration and concurrent credential writes.
4. Native psmux is private and serial, with retries disabled. Inspect JUnit;
   startup requires exactly three executed cases, no skips/failures/errors.
5. Run owning unit tests, normal hooks/type checks and final YAML parsing.
   New tooling features need a happy-path e2e entrypoint test with synthetic
   repositories/artifacts; no server, credentials or real installs are needed.
6. Remote validation is a separate approved batch at the exact candidate SHA.
   Inspect raw tests and packaged source identity; old success stays old-SHA
   evidence. Trigger/permission changes are not validation workarounds.
7. Human checks: spaces/Unicode/other-drive paths; two-pane multiline paste and
   failed buffer without Enter; Stop then follow-up; Quit preserving another
   CLI; disposable upgrade/uninstall preserving unrelated sentinels.

Package A preflight on 2026-11-01 confirmed local HEAD and live origin at full
96ee, with the expected follow-up paths and no unexpected edits. Its focused
Python and Node evidence is retained in the dated closeout; these counts are
not combined with later package runs and are not new remote or production
acceptance.

### Package B checkpoint and verification

Local implementation of #32–34 completed on 2026-11-01 against the selected
checkout; local HEAD and live origin remain full `96ee061d`. Focused tests after
code/formatting corrections: **72 Python passed in 7.31s** and **23 Node
passed**, no skips. These are separate suites. Normal scoped hooks, including
TypeScript, passed at that Package B checkpoint; final hooks for the current
documentation/installer state are pending. `package-b-post-hooks.xml` is in the
external evidence directory. No commit, push or Actions dispatch was performed.

- #32: [current owner register](WINDOWS-INTEGRATION-MAP.json) covers IDs 1–37;
   `audit-windows-delta.py` reports rename-aware cumulative fork/target overlap.
   The v0.19 → 96ee / v0.20 report includes imported upstream changes because
   96ee already integrates v0.20. Its 1,565 cumulative paths and 1,438 unmapped
   review records are not Windows-only defect counts or semantic drop verdicts.
- #33: `release-profiles.json` and `release-profiles.mjs` select the existing
   three exact branch baselines before checkout; the reader's legacy two-file
   stage remains compatible. Workflow eligibility and permissions remain shared.
   Toolchain/test pins remain in canonical `release-inputs.json`; this extension
   does not automatically create future per-release test/toolchain matrices.
- #34: `windows-contracts.json` / `audit-windows-contracts.py` check six Python
   leaves, two facade symbols and three frontend modules. Static import rules
   and facade existence are bounded checks, not dynamic-import or full consumer
   signature verification. The actual Package A JUnit's three required startup
   identities passed; five unrelated POSIX/Linux skips do not weaken that gate.
   The supplied source SHA is labelled asserted invocation metadata, not proof
   of a clean committed artifact's provenance. Remote startup acceptance remains
   pending at a future published candidate.

To verify Packages A/B from the selected worktree without credentials or a live
server, run `.venv\Scripts\python.exe -m pytest tests/scripts/test_windows_delta_inventory.py tests/scripts/test_windows_contracts.py tests/e2e/test_windows_delta_inventory_e2e.py tests/e2e/test_windows_contracts_e2e.py -q -n 0 --reruns 0 --timeout 30`,
then `node --test .github/scripts/ci/release-inputs.test.mjs .github/scripts/ci/release-profiles.test.mjs .github/scripts/ci/release-test-groups.test.mjs`.
Inspect rename endpoints and owner IDs; `UNMAPPED_REVIEW` entries are review,
not automatic retirement. #8 remains a separate contract decision.

### Local item 15 evidence and remaining acceptance

Focused local suites passed separately: **82 tests** across the ownership
helper, installer callers and release tooling; **9 uninstaller tests**; and
**7 installer-caller tests**. These are separate observed suite results, not
one aggregated run. A genuine runner-temp three-wheel `uv` probe inventoried
1,799 entries without detected reparse points. Receipt replacement, state
validation, unexpected-sentinel refusal, uv uninstall and nonrecursive cleanup
also passed. Dependency installation was excluded and this was not an
application smoke test. The complete source-matched bundle roundtrip on CI is
planned and remains pending, as do final hooks for this documentation
checkpoint.

Preflight occurs before uv/PATH changes. Nonempty receipt-free prefixes are
refused by install and uninstall; a missing uninstall prefix is a no-op.
Unexpected content stops cleanup. If a fresh install fails before a receipt is
written, its partial prefix is intentionally left for manual review; do not
clean it automatically. An uninstall uv failure preserves receipt and PATH,
but uv's internal partial changes are not transactionally rolled back. These
are best-effort accidental-collision guards, not hostile-writer or race-proof
filesystem security.

Follow the disposable `-NoPath -SkipPsmux`
install/reinstall/sentinel-refusal/known-sentinel removal/uninstall procedure
in [QUICKSTART](QUICKSTART.md) against a future helper-equipped artifact, in a
disposable Windows account or VM. `-NoPath` prevents adding the install path,
but uninstall still writes the filtered User PATH value; the procedure checks
that it stays unchanged, not that no environment write occurs.
Historical artifact `96ee061d690a26ef37f9d432a98231105fa68d9f` predates the
helper and has no such safety claim. The separate `scripts/install_oss.ps1`
installer is unchanged. #13 Electron authentication changes and the #8
safe-launcher test remain local/unpublished and are not part of this
documentation checkpoint.

### B/C publication checkpoint

Normal scoped hooks and final fork YAML parsing passed. The combined
pre-format suite passed **152 tests** and release Node contracts passed **23**.
After formatting, 145 cases passed and seven installer-caller cases exposed
a PowerShell test-string continuation error; that exact error was corrected
and all seven passed in 20.73s. These are separate source-labelled results,
not a claim that the failed post-format run passed as a whole.
The next source-matched Actions batch checks the committed candidate, including
the complete wheel installer/reinstaller/sentinel-refusal/uninstaller roundtrip.
The B/C checkpoint excludes the local Electron auth and safe-launcher edits;
the desktop auth selector is deferred with its fix. Existing triggers,
permissions, main policy, canonical pins and historical fixtures are unchanged.

Completion means each active boundary has an owner, protected contract and
support limit; new stable integration needs targeted reconciliation rather
than copied Windows policy; and #37 demonstrates reduced maintenance effort.
The [November closeout](archive/ISOLATION-CLOSEOUT-2026-11-01.md) retains exact remote
results, development-artifact limits and outstanding semantic/human review.
