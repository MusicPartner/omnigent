# Open work register (Windows fork)

Single register of open, deferred and decided items. Plans link here instead of
keeping their own lists. "Was" is the ID in the 2026-12-01 review register
(`_evidence/docs-review-20261201/PLANNED-ITEMS.md`). Status is as of 2026-12-02,
HEAD `50a9a3f7b`.

Relevance is to the primary goal: cheap, predictable upstream integrations with
native Windows support. Status values: OPEN, DECISION, DEFERRED, DONE,
PARTLY DONE, SUPERSEDED-IN-PART. Closed as obsolete and omitted: G8, I15, I18, I43.

## Governance and records

| ID | Was | Item | Source | Relevance | Status |
| --- | --- | --- | --- | --- | --- |
| W-001 | G1 | GitHub Actions is enabled; runs are dispatched manually, only affected workflows; no push triggers on integration branches; no `schedule:` on main | [FORK_MAINTENANCE](../../.github/FORK_MAINTENANCE.md) | HIGH | DONE in docs. `RELEASE-INTEGRATION-0.23.md` L19 still says disabled (coordinator) |
| W-002 | G2 | Record Batch B CI results: run 46738720042 on `597d11dae` failed; run 46742985248 on `7341a46bd` not recorded | [RELEASE-0.23](RELEASE-INTEGRATION-0.23.md) | HIGH | OPEN (coordinator) |
| W-003 | G3 | Stale status text: session2 L12, L40-42, L84; RELEASE L121, L190 | [session2](HANDOVER-CURRENT.md) | MEDIUM | PARTLY DONE: roadmap, sources, SKILL and FORK_MAINTENANCE fixed; rest coordinator-owned |
| W-004 | G4 | Protected-branch list omits v0.20 and v0.23 integration branches | `.github/workflows/fork-housekeeping.yml` L155 | LOW | OPEN (workflow change) |
| W-005 | G5 | FORK_MAINTENANCE pointers and push-trigger wording | [FORK_MAINTENANCE](../../.github/FORK_MAINTENANCE.md) | MEDIUM | DONE |
| W-006 | G6 | Worktree rule conflict: "no extra worktrees" vs one temporary baseline worktree | session2 §1; RELEASE-0.23 | LOW | DECISION |
| W-007 | G7 | Record that the evaluate-policy hook omits v0.23 relay-curl and policy cache (intentional) | [roadmap](WINDOWS-ISOLATION-ROADMAP.md) | MEDIUM | OPEN (record in RELEASE-0.23 handover) |

## Release acceptance

| ID | Was | Item | Source | Relevance | Status |
| --- | --- | --- | --- | --- | --- |
| W-008 | R1 | Human acceptance A6 on Windows: install/launch artifacts; Claude and Codex native sessions; two-pane short, multiline and 20 KB paste; Stop then follow-up; file-edit original content; hooks fire; desktop Quit leaves CLI alive; Electron Quit/updater (was R8) | session2 §8 A6; [RELEASE-0.23](RELEASE-INTEGRATION-0.23.md) Human acceptance | HIGH | OPEN |
| W-009 | R2 | Exact executable, launch command, version and instance UI URL for the artifact | RELEASE-0.23 Artifact identity | MEDIUM | OPEN (with W-008) |
| W-010 | R3 | A7 final records: README, roadmap, skill lessons done; memory file and RELEASE validation tables pending | session2 §8 A7 | MEDIUM | PARTLY DONE |
| W-011 | R4 | Final-SHA Lint, Integration, E2E and Docker (runs 46728294207 to 46728313599) | RELEASE-0.23 round 8 | HIGH | DONE on `4de5a24df` only |
| W-012 | R5 | Fork CI round 7 green on `e9d562e00` | RELEASE-0.23 round 7 | HIGH | DONE |
| W-013 | R6 | E2E Linux codex-native poll timeout under xdist: watch later runs | RELEASE-0.23 failure table | LOW | OPEN (watch) |
| W-014 | R7 | E2E UI native codex side-chat test: red in upstream's nightly; non-gating; do not weaken | session2 §5 | LOW | DEFERRED |
| W-015 | R9 | Disposable installer/uninstaller roundtrip with `-NoPath` on a source-matched bundle | [roadmap](WINDOWS-ISOLATION-ROADMAP.md) item 15; [QUICKSTART](QUICKSTART.md) | MEDIUM | OPEN |
| W-016 | R10 | Broad `-m "not posix_only"` sweep required | [qa-matrix](qa-matrix.md); FORK_MAINTENANCE | MEDIUM | DONE (fork job blocking; qa-matrix updated) |

## Isolation and integration (primary goal)

| ID | Was | Item | Source | Relevance | Status |
| --- | --- | --- | --- | --- | --- |
| W-017 | I1 | Batch B leaves: B1 `0b9824742` (+ `8145d5312` claim format), B2 `b6674b445`, B3 `736e10435`, B4 `f455ffc75`, B5 `23ef2c6e9`, B6 `ef40dc69c`, B8a `2425f03f9`, B8b `a2f54d363`, CI `3b8ff265d` | [RELEASE-0.23](RELEASE-INTEGRATION-0.23.md) Batch B | HIGH | DONE |
| W-018 | I2 | B8 remaining MOVE-PARTIAL test files (152 fork-edited upstream test files, 17 restored; progress in `7341a46bd`, `e29dd8ddc`, `39dc795f7`). Inventory `_evidence/batch-b-20261201/b8/` | session2 §8; RELEASE-0.23 Batch B | HIGH | OPEN (in progress) |
| W-019 | I3 | `IS_WINDOWS` monkeypatch inside an upstream test body, `tests/inner/test_codex_native_executor.py` (~L2515) | RELEASE-0.23 Batch B | LOW | OPEN |
| W-020 | new | `routing.py` `transport_locator` kwarg removable once `tests/runner/test_routing.py` stops passing it | `omnigent/runner/routing.py` L188 | LOW | OPEN |
| W-021 | I4 | B7: route literal `["tmux", ...]` argv through one `native/mux` helper (37 literal sites in 14 files outside `native/mux.py`) | session2 §8 C | HIGH | OPEN |
| W-022 | I5 | B7 strategy: session2 mux seam vs XANTH-REVIEW option (a) tmux alias + (d) PATH shim + capability gating | XANTH-REVIEW L89-99 | HIGH | DECISION (before W-021) |
| W-023 | I6 | Register the 44 unregistered shared files and the Batch B leaves in `WINDOWS-INTEGRATION-MAP.json` (34 rows today) | session2 §8 C; ASSESSMENT | HIGH | OPEN |
| W-024 | I7 | File upstream contributions: O_NONBLOCK, reaper target, exclusive binds, TEMP/TMP, user-shell inventory | [UPSTREAM](UPSTREAM.md) | HIGH | OPEN (see W-028) |
| W-025 | I37 | Native file-edit originals: fork fix `cecee1a4c` done; upstream filing open | RELEASE-0.23 | HIGH | DONE in fork; upstream OPEN (W-024) |
| W-026 | I8 | Upstream comments: #11597, #10934, #11598, #5852; offer #11609 answer; suggest closing #11596 duplicate | XANTH-REVIEW L104-113 | MEDIUM | OPEN |
| W-027 | I9 | Refresh upstream watch (#11596, #11598, #11609, #10934, #8660, #5852) before acting | session2 §8 | MEDIUM | OPEN |
| W-028 | new | Upstream contribution drafts | user direction | MEDIUM | DEFERRED (user said not now) |
| W-029 | I10 | Phase D: psmux control-mode experiment, time-boxed; promote only if at most 5 small patches outside `control_bridge.py` | session2 §8 D; `terminal-lifecycle-report` §8 | MEDIUM | OPEN (not started) |
| W-030 | I11 | Roadmap F: complete post-plan integration census (zero unexplained candidates) | [roadmap](WINDOWS-ISOLATION-ROADMAP.md) | HIGH | SUPERSEDED-IN-PART (W-023 and Batch B) |
| W-031 | I12 | Roadmap G: review every census point and rank simplification candidates (no artifact yet) | roadmap | HIGH | OPEN |
| W-032 | I13 | Roadmap H: approved small batches from G candidates | roadmap | MEDIUM | SUPERSEDED-IN-PART |
| W-033 | I14 | Roadmap I: measured acceptance and handoff (conflict count, post-merge fix commits, shared-file count, unregistered count) | roadmap; session2 §8 | HIGH | OPEN |
| W-034 | I19 | Conflict baseline: 32 after merge fixes (RELEASE-0.23) vs 34 after isolation steps; SKILL now cites both | [SKILL](../../.claude/skills/omnigent-release-integration/SKILL.md) | HIGH | DONE in docs (scripted measurement is W-033) |
| W-035 | I20 | Xanth review rows 12, 18, 20 not yet analysed; adopt, keep-ours or reject each idea | XANTH-REVIEW L16-41 | HIGH | OPEN |
| W-036 | I21 | Upstream-ready patch with fail-before test for every fork fix (no export exists) | XANTH-REVIEW row 24 | HIGH | OPEN |
| W-037 | I22 | TERM `default-terminal` for psmux | XANTH-REVIEW row 12 | HIGH | DONE (analysis): psmux panes default to `xterm-256color`; no change needed ([lessons](../../.claude/skills/omnigent-release-integration/references/windows-lessons.md)) |
| W-038 | I17 | Gate 0 deferred: Electron auth-only edits and pnpm whole-web gate (#13/#14); credential lock, privacy and ACL (#16/#25); hook reproducibility and formatter failure on 1,469 files (#27/#36); rows #18-28 | archived GATE-0; roadmap L500-528 | LOW | DEFERRED |
| W-039 | I16 | Gate 0 deferred: batch launcher `%*` and `&` handling (`sandbox.py`) | roadmap; archived GATE-0 | MEDIUM | DEFERRED |
| W-040 | I23 | Codex startup-prompt keep-alive (X-05): analyse whether psmux shows the prompt | XANTH-REVIEW row 20 | MEDIUM | DEFERRED |
| W-041 | I24 | `#5852` stdio hardening: commit `b71c1deea` unread; adopt only if it removes the `cli.py` env hunk | XANTH-REVIEW row 18 | MEDIUM | OPEN |
| W-042 | I25 | Lifecycle evidence reads without POSIX fds: `claude_native/lifecycle.py` uses `O_NOFOLLOW` with no Windows branch (PRD P2-02) | PRD L56; XANTH row 15 | MEDIUM | OPEN |
| W-043 | I26 | User-shell inventory: pwsh, powershell, cmd, Git Bash; exclude WSL aliases (PRD P2-01) | PRD L55 | MEDIUM | OPEN |
| W-044 | I27 | Attachment regression cases (binary CRLF, Ctrl-Z, junction, link folder) as Windows tests | XANTH-REVIEW row 17 | MEDIUM | OPEN |
| W-045 | I28 | TCP runner transport hardening. Reviewed 2026-12-01; decided 2026-12-02: not needed now. The TCP runner transport is used only when `OMNIGENT_RUNNER_TCP_BASE_URL` is set by hand; no production code sets it, and the default websocket tunnel authenticates with a binding token. Reopen trigger: any code, installer or doc starts setting that variable. Proposed fix if reopened: per-launch bearer token on both sides via the existing runner auth middleware (check WebSocket coverage), fail closed without it, loopback only | `_evidence/tcp-auth-review-20261201/notes.md` | MEDIUM | Not needed now (decided 2026-12-02) |
| W-046 | I29 | Real Windows launch of the Claude SDK CLI under the configured policy (PRD P2-06) | PRD L60 | MEDIUM | OPEN |
| W-047 | I30 | pnpm static pattern for Node shims, fail-closed refusal (PRD P1-04) | PRD L54 | LOW | OPEN |
| W-048 | I31 | Capture route lacks clipboard, scrollback, bracketed paste, alt-screen and raw input (PRD P0-02) | ASSESSMENT; XANTH | MEDIUM | OPEN (feeds W-029) |
| W-049 | I32 | Pane-liveness probe: `display-message` confirmed on live psmux; dead-pane remain-on-exit not proven | RELEASE-0.23; [lessons](../../.claude/skills/omnigent-release-integration/references/windows-lessons.md) | MEDIUM | OPEN |
| W-050 | I33 | psmux exit status placeholder (exit 37 reports 0) | session2 §6 | MEDIUM | DEFERRED (accepted limit, [SUPPORT-LIMITS](SUPPORT-LIMITS.md)) |
| W-051 | I34 | Cursor on Windows: smoke-tested only; no acceptance | RELEASE-0.23 | MEDIUM | DEFERRED |
| W-052 | I35 | Pane reaper `"main"` hard-coded target | `runner/app.py` | HIGH | DONE (`b6674b445`; `"main"` kept as fallback) |
| W-053 | I36 | psmux orphan sweep and owner claim; always attempt `kill-server` in `close()` | RELEASE-0.23 Batch B | HIGH | DONE (`0b9824742`, `8145d5312`) |
| W-054 | I38 | Retire fork eager unsandboxed tmpdir `elif` (upstream lazy creation #13957) | RELEASE-0.23 Batch B | MEDIUM | DONE (`ef40dc69c`) |
| W-055 | I39 | MCP `set_disabled` cannot persist on Windows (fcntl only); candidate `msvcrt.locking` A v0.24 test that calls `set_disabled` directly (`test_strict_mcp_early_exit_keeps_disables`) is `posix_only` in the marker registry, citing this item (2026-12-03). Upstream proposal drafted and validated on Windows (2026-12-03): use the shared `filelock.FileLock` in `set_disabled` ([draft](upstream-prs/disabled-servers-lock-PR.md)); the fork adds no code meanwhile. | session2 §5 | MEDIUM | DEFERRED |
| W-056 | I40 | `pi_mcp` private-file ACL relies on inherited ACLs on Windows | session2 §5 | LOW | OPEN |
| W-057 | I41 | Web and Electron Windows path linkification (`startsWith("/")`), cosmetic | session2 §5 | LOW | OPEN |
| W-058 | I42 | `docker-build.yml` `image_tag` default `0.20.0.mp` is stale; keep `publish=false` | session2 §5 | LOW | DEFERRED |

## Product tracks

| ID | Was | Item | Source | Relevance | Status |
| --- | --- | --- | --- | --- | --- |
| W-059 | D1 | Attachment live acceptance on Claude and Codex native (png, zip, resume, resize) | [ATTACHMENT-DELIVERY-PLAN](ATTACHMENT-DELIVERY-PLAN.md) | MEDIUM | OPEN |
| W-060 | D2 | Codex sandbox read of the private attachment cache; approval-policy decision | ATTACHMENT-DELIVERY-PLAN | MEDIUM | DECISION |
| W-061 | D3 | Copilot filesystem and image attachments | ATTACHMENT-DELIVERY-PLAN | LOW | DEFERRED |
| W-062 | D4 | Claude debug capture on Windows: secure diagnostic file operations | PRD L57 | LOW | DEFERRED |
| W-063 | D5 | Private job launcher: signed artifact with an approved signer; fail-closed strict native mode until then | [PRIVATE-JOB-LAUNCHER-PLAN](PRIVATE-JOB-LAUNCHER-PLAN.md) | LOW | OPEN |
| W-064 | D6 | Launcher release workflow run, clean-machine AV/SmartScreen check, release-default and rollback plan | PRIVATE-JOB-LAUNCHER-PLAN | LOW | OPEN |
| W-065 | D7 | Launcher x64-only; ARM64 and x86 need separate evidence | PRIVATE-JOB-LAUNCHER-PLAN | LOW | DEFERRED |
| W-066 | D8 | Brokered signer deferral; Job Object is not FS/network isolation | PRIVATE-JOB-LAUNCHER-PLAN; archive PARITY-NEXT-STEPS | LOW | DECISION |
| W-067 | D9 | Hardened filesystem/network sandbox, ConPTY raw parity, signed/ARM64/service distribution (roadmap #29-31) | roadmap | LOW | DEFERRED |
| W-068 | D10 | Sandbox backend choice after maintainers pick a threat model | [ADR](../windows-first-class-support-adr.md); [sandbox-isolation-design](sandbox-isolation-design.md) | LOW | DECISION |

## Documentation and skill

| ID | Was | Item | Source | Relevance | Status |
| --- | --- | --- | --- | --- | --- |
| W-069 | S1 | Move superseded and merged docs to archive; repoint links | this review | MEDIUM | DONE |
| W-070 | S2 | Refresh SKILL.md, sources.md, windows-lessons.md, integration record template | skill | HIGH | DONE |
| W-071 | S3 | ADR status and documentation map | [ADR](../windows-first-class-support-adr.md) | MEDIUM | DONE |
| W-072 | S4 | qa-matrix CI-level table matches fork-release-ci | [qa-matrix](qa-matrix.md) | MEDIUM | DONE |
| W-073 | — | Push triggers. Resolved: `fork-release-ci.yml` has no `push` trigger (it keeps `pull_request` and `workflow_dispatch`), and fork validation is manual dispatch. Upstream-owned workflow files on main are not edited: changes to main are out of scope for integration work, and every upstream sync would restore them. Observed: the 2026-12-01 sync of main started no workflow runs; the 2026-10-30 and 2026-10-31 syncs did (CI, UI Preview and web Tests failed on 2026-10-30) | gh run list --event push | HIGH | DONE (decided 2026-12-02) |

## Added 2026-12-02 (isolation round 2 and review)

Source for the review rows: the code review of `1d191379f..7cb0ea0ef`. The fixes it
led to are in `b49c3e288`. "F" numbers are the review's finding numbers.

| ID | Was | Item | Source | Relevance | Status |
| --- | --- | --- | --- | --- | --- |
| W-074 | F1 | Codex policy and router hook argv is rebuilt in the leaves (copied from upstream's argv). Windows skips the allow-cache guard because it uses `/bin/sh`. Add an argv-equivalence test | review F1; `codex_native/windows_app_server.py` | MEDIUM | OPEN |
| W-075 | F3 | `_MUX_AWARE_HARNESSES` claim: codex and claude still use the literal `"tmux"` in attach and registry paths. This works only while psmux's tmux alias is on PATH. Verify it or drop the exemption | review F3 | MEDIUM | OPEN |
| W-076 | F6 | No test that `create_app` wires the runner locator; private `RunnerRouter` attributes are rebound after construction | review F6; `server/windows_runner_transport.py` | LOW | OPEN |
| W-077 | F9 | Readiness cache key ignores the tmux alias check; a bare `False` loses the reason text | review F9 | LOW | OPEN |
| W-078 | F10 | `cleanup_runners` and `terminate_daemon` replace whole upstream bodies on Windows (older drift, now less visible); the wrappers lack `functools.wraps` | review F10; `host/windows_daemon.py` | LOW | OPEN |
| W-079 | F11 | `IS_WINDOWS` is read from different modules (cli, windows_daemon, native_shell) | review F11 | LOW | OPEN |
| W-080 | F12 | `_windows_sandbox_override` is set with `setattr`, not as a dataclass field | review F12 | LOW | OPEN |
| W-081 | F14 | Route-hook re-quoting assumes upstream's current `shlex.join` string | review F14 | LOW | OPEN |
| W-082 | new | Upstream main adds `model_access` to terminal launches. The registry seam (`terminals/windows_registry.py`) sends those launches to upstream's tmux builder, which is wrong on Windows. Confirmed at the v0.24 merge (`c7d89f736`): the seam still passes such launches to the upstream builder, and model access needs a sandbox, so this needs a Windows design | `_evidence/round11-20261202/FACTS.md` | HIGH | OPEN |
| W-083 | new | `runner/content_search.py` now equals the v0.23.0 text (2026-12-02). Upstream rewrote it and moved the search script to `omnigent/workspace_content_search.py`. At the v0.24 merge that rewrite trips the `_SEARCH_SCRIPT` edit check and the registry fingerprints: re-derive the wrappers then, move the Windows transport to `CallerProcessOSEnvironment.shell`, and retarget `tests/runner/test_content_search_windows.py`. The merge (`c7d89f736`) retargeted the patches to `omnigent/workspace_content_search.py` and updated the fingerprints. The transport stays on `launch_command` (W-086) | FACTS; [roadmap](WINDOWS-ISOLATION-ROADMAP.md) | HIGH | DONE (v0.24 merge) |
| W-084 | new | `web/src/store/chatStore.test.ts`: upstream split it into `chatStore.testHarness.ts` and per-topic files. At the merge, port the fork's ready-heartbeat harness edits into `chatStore.testHarness.ts` (ready default true) and put the image-only first-turn test in a fork-owned `chatStore.fork.test.ts`. Done in the merge: `chatStore.test.ts` equals upstream | FACTS | HIGH | DONE (v0.24 merge) |
| W-085 | new | `web/src/store/forkSessionReady.ts` `tapStreamReady` duplicates `sse.ts` framing. Add a dedicated test so a framing change cannot silently delay the first send by the 120 s timeout. Drop candidates: the now unused fork `onEvent` callback in `web/src/lib/sse.ts`; the fork pending-question invalidation, if it duplicates upstream's inbox query key (after a test) | FACTS | MEDIUM | OPEN |
| W-086 | new | `os_env.py` (11 fork edits) carries the fork `launch_command` feature used by content search and `environment_filesystem`. Candidate for an upstream contribution together with the portable `O_NONBLOCK` fix | FACTS; [UPSTREAM](UPSTREAM.md) | LOW | OPEN |
| W-087 | new | Fork edits in upstream test files (742 hunks) are the largest remaining merge cost: mostly body edits, pinned `CONTRACT_TESTS` in `test_terminal.py`, and harness rewrites in `test_launch_failure_cleanup.py`. Move them to sibling files where the contract allows Progress 2026-12-03: whole fork-added tests moved to siblings in 15 files (691 to 94 fork-added lines; 5 files identical to the release). Remaining are body edits, tests that depend on upstream autouse fixtures (claude_native bridge 8, codex_native 1, codex_executor 2, model_catalog_store 2) and CI-pinned tests. | FACTS; extends W-018 | HIGH | OPEN |
| W-088 | new | Local Windows hangs: the `claude_native` exit-on-escape-dialog and shell-mode-draft tests loop on "confirming workspace selected" (present at HEAD before this round); `test_read_file_content_has_no_agent_line_cap` hangs locally (no baseline check yet) | FACTS | LOW | OPEN |
| W-089 | new | Central registry (`omnigent/_fork/`) does not support properties yet. Two harness properties still carry fork edits. Add property support, then move them into the registry Done 2026-12-03: the registry wraps property getters (`omnigent/_fork/patches.py`, guard test included); `AcpCliHarness.login_command` and `OpenClawAgentEntry.command_line` moved to patches and both files are back to the release text. | FACTS; [roadmap](WINDOWS-ISOLATION-ROADMAP.md) (registry section) | MEDIUM | DONE |
| W-090 | new | Registry patches `python -m` only for `cli.py` (one `apply_main` line). Other `python -m` modules are unpatched; the guard test checks that `main()` does not use patched names | FACTS; `tests/test_fork_patch_guards.py` | LOW | OPEN |
| W-091 | new | 36 of 85 registry patches are unguarded (49 are fingerprinted) (injected names and module proxies). Injected names fail loudly; module proxies are pinned by count. Decide whether any need a stronger guard | FACTS; `tests/test_fork_patch_guards.py` | MEDIUM | OPEN |
| W-092 | new | Remaining mid-body edits (`bridge.py` 21, `os_env.py` 9, kimi credentials, qwen) cannot move into the registry without copying upstream code. They are upstream-contribution candidates when contributions reopen | FACTS; [roadmap](WINDOWS-ISOLATION-ROADMAP.md) (registry section); W-086 | MEDIUM | DEFERRED (contributions not now) |
| W-093 | new | Human acceptance build: `50a9a3f7b` (all workflows green, round 18) replaces `810b2780d` as the acceptance target. Record the result with W-008 | release record | HIGH | DONE (decided 2026-12-02) |

## Added 2026-12-03 (v0.24 merge)

Source: the v0.24.0 merge `c7d89f736` and CI rounds 1 to 3 ([record](RELEASE-INTEGRATION-0.24.md)).

| ID | Was | Item | Source | Relevance | Status |
| --- | --- | --- | --- | --- | --- |
| W-094 | new | `omnigent/inner/model_auth.py` calls `os.getuid()` without a guard (line 95), so this path raises `AttributeError` on Windows. The affected tests in `tests/inner/test_model_auth.py` are marked `posix_only`. Add a Windows owner check or skip Fixed 2026-12-03: a registry wrapper (`omnigent/inner/windows_model_auth.py`) refuses with `PermissionError` when `os.getuid` is missing, so profile token minting reports provider authentication instead of crashing. The new v0.24 `geteuid` call in `sandbox._validate_trusted_hardlink_aliases` is unreachable on Windows (no spawn-wrap backend). | v0.24 merge | HIGH | DONE |
| W-095 | new | New v0.24 call sites that build shell text with no Windows transport yet: `pi_native/main.py` `pi_version`, `inner/claude_model_access.py` `shlex.split(helper)` (line 939), `policies/builtins/gitlab.py` (line 448). `terminals/shell_inspection.py` degrades safely. Cmd.exe quoting leaves some metacharacters unquoted and PowerShell quoting misses typographic quotes; the drafted command-text helper covers both. Route them through the command-text helper once the upstream command-text proposal lands Prepared 2026-12-03: listed in the command-text impact document (section 2.6). | v0.24 merge; [PR proposal](upstream-prs/command-text-PR.md) | MEDIUM | OPEN |
| W-096 | new | Native Windows, local only: `test_content_search_process_boundaries[timeout]`, `[long-line]` and `test_content_search_read_errors_keep_partial_results[.env]`, `[.ignore]` fail at both `5a14531b2` (v0.23) and `c843c2585`. They are outside the Windows CI selection. The read-error cases rely on `chmod(0)`, which does not deny reads on Windows Resolved 2026-12-03: the marker registry gained per-parameter targets; `[timeout]` and `[long-line]` fake ripgrep with a shebang script and the read-error cases rely on `chmod(0)`, so those four are `posix_only` with those reasons, and `[missing]` still runs on Windows. | local baseline run 2026-12-03 | LOW | DONE |
| W-097 | new | Pi on Windows gets no commands from enabled Claude plugins: upstream v0.24 skips them because Pi names a command after its prompt file and `plugin:command` is not a legal Windows file name. Options for a later decision: another separator (user-visible names change, collisions need a rule) or a generated Pi extension that registers the exact names. The upstream tests that expect commands are `posix_only` in the marker registry | round 6 triage (`_evidence/v024-integration-20261202/sweep/`) | LOW | OPEN |
| W-098 | new | Claude model access on Windows reports "sign in again" where the real cause is `os.O_NOFOLLOW` missing (`claude_model_access.py`, swallowed by its auth error handling). Part of the W-082 design: refuse model access on Windows with a clear message | round 6 triage | MEDIUM | OPEN |
| W-099 | new | The broader Windows sweep in fork-release-ci prints nothing after collection in the job log, even when it passes; results exist only in the uploaded JUnit. Rounds 5 and 6 could not be diagnosed from the log. Consider streaming progress (for example unbuffered output) when the workflow is next changed | rounds 5 and 6 | LOW | OPEN |
| W-100 | new | The fork passes `**_proc.spawn_kwargs()` to the harness runner spawn in `omnigent/runtime/harnesses/process_manager.py` on every platform. On Linux and macOS that adds `start_new_session=True`, which upstream v0.24 does not set, so fork code changes POSIX behaviour. Make it Windows-only (pass only `creationflags` on Windows), with a POSIX test showing the upstream spawn arguments | footprint classification 2026-12-03 (`_evidence/v024-integration-20261202/footprint/class-D.csv`) | MEDIUM | OPEN |
| W-101 | new | Reduce the fork footprint in upstream files before the v0.25 merge, after v0.24 human acceptance. Measured at `327f8ae35`: 202 upstream files edited (5,614 changed lines), 197 of them carried over from v0.23 and older. Fork-side moves (sibling test files, marker registry plus one collection hook and a symlink-privilege skip plugin, registry wrappers and leaf calls, reverts) bring it to about 134 files; general fixes accepted upstream to about 81. Order: mechanical marker and plugin moves and verified reverts; sibling test files (pinned contract test bodies stay); product code to wrappers, `claude_native/bridge.py` last; upstream PRs only with maintainer approval each. Per-file data: `class-A.csv` to `class-D.csv` | `_evidence/v024-integration-20261202/footprint/` | HIGH | OPEN |
| W-102 | new | Self-hosted updates for Windows users (approved 2026-12-03): one per-user MSI updates CLI and desktop; each build is numbered by date, `<version>+win.<yyyymmdd>[.<n>]` (files and URLs use `-win.`); a static folder on the maintainer's internal host (exact URLs only, no listing) serves `latest.json` and immutable releases. Client implemented in `omnigent/windows_msi_update.py` with registry wrappers on `update_check.fetch_latest_version`, `update_check._read_installed_wheel_info` and the `omni upgrade` callback; active only on Windows when the MSI set `OMNIGENT_UPDATE_URL` and its `Release` marker. Enforces HTTPS, no redirects, a 64 KB manifest, relative `.msi` paths, strictly newer versions, size and SHA-256, an optional signer and fixed `msiexec /i` arguments. Tests: `tests/cli/test_windows_msi_update.py`. The MSI builder, PRD and host names stay outside this repository. Open: code-sign the MSI to enable the signer check; the MSI hash is verified before `msiexec` starts, so a same-user process could swap the file in between (re-hash immediately before launch, or launch from a handle-locked copy) | auto-update analysis 2026-12-03 (`_evidence/v024-integration-20261202/autoupdate/`) | HIGH | IMPLEMENTED (CI pending) |
| W-103 | new | Accepted v0.24 exception: upstream nightly E2E `tests/e2e/test_pi_compact_restart_resume.py::test_pi_compacted_session_resumes_compacted_after_restart` exceeds the 32,768-token mock context (Pi does not compact in time). It fails the same way in upstream's scheduled runs since at least 2026-11-26. Recheck at the next integration; drop the exception once upstream fixes it | round 8 E2E 47131757189; upstream 47072284463 | LOW | DONE (fixed by upstream `86168e8eb`, cherry-picked; green in round 13) |
| W-104 | new | `tests/harnesses/claude_native/test_claude_native_hook.py::test_windows_hook_commands_preserve_backslash_paths_for_posix_shell` fails on Windows: it expects forward-slash interpreter paths, but since the 2026-12-02 single-pass `windows_hook_settings` rewrite the hook commands keep native backslash paths. No CI job runs it (it is outside the fork-owned lists and upstream CI does not run fork tests). Decide which form real Claude hooks need on Windows, then fix the test or the leaf, and add it to the fork-owned CI list; move it to a sibling file with W-101 | found 2026-12-03 while removing a local path from it | MEDIUM | OPEN |
| W-105 | new | Security review 2026-12-03, fixed: the `windows_jobobject` backend now refuses policy it cannot enforce (network deny, egress rules, credential proxy, git_ssh, tcp_egress) instead of accepting it silently; psmux terminal panes apply an active sandbox's environment allowlist as POSIX terminals do; CLI login tokens (`auth_tokens.json`) are written with an owner-only protected DACL | security review 2026-12-03; [SUPPORT-LIMITS](SUPPORT-LIMITS.md) | MEDIUM | DONE |
| W-106 | new | Hardening gap: the default Windows sandbox exec launcher is a `.cmd` that forwards arguments through cmd.exe, so argument data could be interpreted by cmd. Rarely reached (harness validation refuses `windows_jobobject` for every harness). Fix: make the native launcher the default, or refuse cmd metacharacters in forwarded arguments. Related to W-039 | security review 2026-12-03 | LOW | OPEN |
| W-107 | new | Hardening gap: plugin and skill containment checks use `is_symlink()`, which does not see NTFS directory junctions. Add junction and reparse-point checks (`Path.is_junction()` or `FILE_ATTRIBUTE_REPARSE_POINT`). The skill-source part is a small upstream candidate | security review 2026-12-03 | LOW | OPEN |
| W-108 | new | Hardening gap: some private bridge and staging directories skip owner and ACL checks on Windows; this matters only with a shared TEMP. Fix: reuse the protected-DACL helper in `omnigent/inner/claude_sdk_key_file.py`. Related to W-056 | security review 2026-12-03 | LOW | OPEN |
| W-109 | new | Hardening gap: the Job Object backend sets only kill-on-close (its docstring suggests CPU and memory limits), assigns the process after spawn, and continues uncontained if assignment fails. Fix: fail closed when assignment fails and correct the docstring. Related to W-066, W-067 | security review 2026-12-03 | LOW | OPEN |
| W-110 | new | Upstream candidate (small): `tests/inner/test_claude_sdk_windows_api_key_helper.py::test_windows_key_file_has_a_protected_current_user_acl` used `Set-Acl`, which needs a privilege that non-elevated users lack; the fork changed it to `icacls` | security review 2026-12-03 | LOW | OPEN |
| W-111 | new | No feature may require Developer Mode (maintainer, 2026-12-03). Fixed: Codex `auth.json` sync plus symlink/hard link, Codex home directories, Kimi home, Pi agent resources and MCP file, Antigravity Gemini trees and bundle framework skills use a symlink when allowed, else a junction or hard link (`omnigent/inner/windows_links.py`); tests simulate refused symlinks. Not covered (low): `inner/bundle_skills.py` copy fallback, `cli_diagnostics.py` `latest-cli.log` pointer | symlink audit 2026-12-03 | HIGH | DONE |
| W-112 | new | Codex `memories_1.sqlite` is copied into private homes without symlink rights, so memories written in a session do not reach `~/.codex`. A hard link is unsafe (SQLite in WAL mode keeps its WAL file beside the opened path). Codex's `sqlite_home` / `CODEX_SQLITE_HOME` moves all six state databases (memories, state, logs, goals, queue, thread history), which would end private-home isolation, so it is not used. Needs a memories-only path setting in Codex | symlink audit 2026-12-03; codex-rs `config_toml.rs`, `state/src/sqlite.rs` | MEDIUM | OPEN (upstream request) |
| W-113 | new | About 180 runner temp dirs (`runner-specs-*`, `omnigent-osenv-*`, skill bundles, terminal dirs) were left on the maintainer's machine, all from 2026-11-30 to 2026-12-02 development and test sessions whose hosts or runners were killed. Normal stops clean up: the host's Windows stop signals the runner's shutdown listener (`host/runner_process_stop.py`, `runner/windows_entry.py`), and a runner stopped on 2026-12-03 removed its dir. A crashed runner leaks the same way on POSIX, so this is not a Windows gap; no fork sweep is added | user report 2026-12-03 | LOW | OPEN (upstream candidate) |
| W-114 | new | Some `~/.omnigent/codex-native/<id>` dirs were left holding only `owner.pid` (a partial delete, likely files still open). Check the Codex bridge prune on Windows once W-113 lands | user report 2026-12-03 | LOW | OPEN |
