# PRD: Native Windows compatibility and upstream-aligned architecture

**Status:** Proposed engineering handover, 1 December 2026. Batch B was approved on 2026-12-01 and is partly executed (see [RELEASE-INTEGRATION-0.23.md](RELEASE-INTEGRATION-0.23.md) Batch B and [OPEN-WORK.md](OPEN-WORK.md)). Requirements below are unchanged.  
**Repository:** MusicPartner/omnigent  
**Reference:** xanth/omnigent and relevant upstream contributions  
**Target:** Native Windows, no WSL; preserve the existing Linux/macOS behavior  
**Primary outcome:** Reduce the cost and regression risk of every future upstream integration while maintaining native Codex CLI, Claude Code and other supported harness functionality.

## 1. Decision and scope

Continue the existing MusicPartner Windows isolation and v0.23 release-integration work. Do not start a parallel redesign, merge Xanth wholesale, or replace psmux without evidence. Treat upstream as the authority for shared behavior; prefer independently upstreamable portability fixes and narrow platform seams for functionality that genuinely requires a fork.

Keep the current production psmux capture backend as the baseline. Investigate reuse of upstream terminal control streaming with psmux before evaluating RMUX as an alternative. The goal is to remove duplicate behavior, not to maximize the number of backends. Preserve Windows filesystem, process, credential and distribution protections. A smaller diff is not a reason to weaken a contract.

### Baseline and evidence

| Ref | Exact revision |
|---|---|
| MusicPartner Windows isolation | `06b3c4e2d816e2609a746ad51f816c3ae486a7b5` |
| Xanth native terminals | `da3b0a719ce84ba7ec091c4ce4ca2720685a67fb` |
| Upstream v0.23.0 | `033963227a3b54803ae00c5ef0f0f6fe97f5549d` |
| Recorded actual merge base | `82e771b99df260c5034183952c6af41a30435000` |

The existing roadmap reports 70 -> 32 conflicted files for the v0.23 dry merge and zero conflicts in 117 Windows-only leaf files. Its 32-file breakdown is 7 version/lock, 3 shared production policy, 1 shared UI state and 21 tests. These are repository-reported measurements, not a new local merge. The integration record uses an earlier source SHA than the reviewed branch head. Reconcile this before editing. The historical successful Windows artifact/test run is not acceptance of the current SHA.

Start by reading the current release record, isolation roadmap, ownership register, repository instructions, contract audits and active worktree/branch state. Do not overwrite or duplicate work already in progress. Revalidate each item below against the actual integration target; an open PR can describe a fix that is already present through another change.

## 2. Functional and architectural requirements

**FR-1 Native CLI:** Codex native TUI and app-server, Claude native, Pi and other explicitly supported harnesses run as Windows processes without WSL. Preserve exact launch arguments, authentication, session resume, policy/approval handling, MCP connectivity, cancellation and terminal interaction. Distinguish unsupported capabilities from launch failures.

**FR-2 Platform boundary:** Keep the existing `TerminalMuxBackend`, registry and Windows leaf modules. Extend only the minimum observed seams required for backend selection, endpoint identity, ownership, liveness, attach/transport and capability reporting. Do not introduce a second application core or a universal platform framework. Shared callers retain upstream semantics. Prefer explicit small interfaces over runtime monkey-patching, copied functions or broad platform conditionals.

**FR-3 Capability semantics:** Backend executable presence alone is insufficient to establish support. Model and verify what the selected backend actually provides: argv launch, query ownership, transport, resize, paste, Unicode/ANSI, status/exit reliability, session liveness and cleanup. Unsupported status or exit data must remain unknown, not be fabricated. Preserve the existing Claude status fallback.

**FR-4 Security:** Preserve native ACL/reparse-point checks, handle-relative operations, bounded binary reads, ownership verification, safe process-tree termination, authenticated Windows IPC, credential filtering, and unsupported-policy rejection. Job Objects are process containment, not equivalent to Linux filesystem/network sandboxing. Never silently weaken policy when a launcher or transport is unsupported.

**FR-5 Upstream absorption:** Classify every patch as upstream-owned, generic portability fix, necessary platform extension, packaging-only, test-only or obsolete. Maintain provenance and a removal condition. Prefer already merged upstream implementations; keep independent fixes reviewable and upstreamable. Do not submit duplicate PRs.

## 3. Reconciliation backlog

Priorities below are proposed engineering priorities, not maintainers' assignments. P0 = release integration invariant; P1 = high-risk correctness/security investigation or fix; P2 = portability/usability; P3 = optional evaluation. A verified release-blocking regression belongs in P0/P1 regardless of its initial label.

| ID | Source / observed state | Required disposition |
|---|---|---|
| P0-01 | #11606 supersedes #11595; present in v0.23 | Inherit configured bridge roots for Codex, Pi, Antigravity and OpenCode and pinned MCP relay environment. Test relative data-dir anchoring and isolated instances. No duplicate patch. |
| P0-02 | #11495 merged, present in v0.23; MP capture route bypasses upstream control bridge | Preserve upstream browser/query handling. Verify actual query ownership for capture and any streaming backend. Do not run POSIX probe unchanged against Windows; do not suppress a query without evidence its reply is handled. |
| P0-03 | #11597 scratch directory; equivalent behavior present in both | Reconcile with upstream; test sandbox:none, file tool, config privacy, cleanup and helper restart. Preserve any necessary existing private-temp semantics. |
| P0-04 | #11591 structured launch errors and #11590 status relay | Preserve MP's existing capability-aware launch diagnostics and `program_status_relay_supported()` fallback; keep required contract tests. |
| P0-05 | #4475 timezone and old Xanth IPC authentication | Inherit upstream `tzdata`, per-spawn bearer-token gate, and new authenticated control routes; verify exact-SHA tests. |
| P1-01 | #11598; MP/target unconditional SO_REUSEADDR in CLI/local picker | Preserve MP relay non-reuse and implement Windows exclusive bind behavior for server/listener/port selection. Test concurrent Windows listeners, already-occupied reused ports, fast restart, IPv4/IPv6 as supported, multi-session relay routing. POSIX unchanged. |
| P1-02 | #11590 socketless orphan recovery; MP psmux creation/maintenance gap | Trace all ownership writers, endpoint creation and cleanup paths. If reproduced, add backend-aware ownership and reaping. Missing endpoint file is not proof of death. Preserve state on unknown failure; retry boundedly. Test crash, partial launch, host restart, PID reuse/foreign owner, surviving unrelated processes and successful cleanup. |
| P1-03 | #11596 and #10934; TEMP/TMP absent from both allowlists | Prefer the existing common environment boundary. Preserve TEMP/TMP across foreground/daemon/runner paths while retaining secret filtering; prove custom temp roots and orphan discovery. |
| P1-04 | #11590 Node shim; Pi RPC/native launch argument integrity | Keep MP's native Codex and known Pi resolvers. Trace all startup/readiness/model-probe/native/SDK paths; test exact argv including policy/tool restrictions. Support npm/pnpm layouts when necessary. Do not silently run an unresolved wrapper if restrictions can be dropped. Any dynamic probe requires a trusted input, clean env, off-loop execution and bounded descendant/pipe cleanup. |
| P2-01 | #11592 and #8660; MP/target shell inventory returns bash | Offer installed pwsh, powershell, cmd, and verified Git Bash. Separate user-shell and agent-tool policies. Exclude WSL launcher aliases; preserve POSIX login-shell behavior. |
| P2-02 | #11594; lifecycle reader POSIX-only in MP and v0.23 | Adapt Windows owned regular single-link file reads, preserving size checks, no-follow/reparse defenses, ACLs and binary semantics. Verify SessionStart/Stop/SessionEnd and sanitized evidence. |
| P2-03 | #11590 debug capture; POSIX-only in MP/target | Add secure Windows diagnostic file operations with rename/delete sharing where rotation requires it; drain old file and follow replacement. Verify marker bounds, file identity, partial writes and junction refusal. Do not weaken attachment security. |
| P2-04 | #11593 / #11609 path-based attachment fix | Do not replace MP's stronger handle-relative implementation. Learn from binary integrity, junction, partial-write, collision and substitution regression tests. Share primitives only when security contracts match. |
| P2-05 | #5852 daemon stdio; upstream helper already present; MP additionally forces PYTHONUTF8=1 | Test legacy-code-page startup and child environment; remove redundant override only if behavior is equivalent and user-configured encoding is preserved. |
| P2-06 | #5826 Claude SDK executable path | Validate real Windows launch under configured policy; retain MP native launcher/containment as needed. Do not replace it with an uncontained raw process or a Python source path supplied to CreateProcess. |
| P3-01 | Xanth control-mode architecture; psmux v3.4.0 control mode documented | Time-box an isolated compatibility experiment after baseline integration. Compare capture, psmux control mode and pinned RMUX; use MSYS2 shim as reference only. Keep capture unless streaming meets all required gates. |

Record each item as `upstream / already covered / adopt / adapt / defer / reject` with exact source references, observed result and owning regression tests. Recheck current PR states; do not copy overlapping stacked PRs or reimplement absorbed fixes.

## 4. Terminal architecture decision record

Current MP uses capture/send polling at 250 ms with screen reconstruction; upstream and Xanth use tmux control-mode streaming. The existing factory protocol does not by itself abstract later operations. `terminal_attach.py` branches by backend name; maintenance still invokes the tmux-oriented reaper. Avoid creating a parallel orchestration stack. Put only necessary behavioral differences at the boundary, with one shared attach policy and explicit backend-specific capabilities. Reuse upstream WebSocket protocol and UI wherever possible.

Compare exact binaries and versions, not their marketing claims or `tmux -V` string. For the control-mode spike, enumerate the actual upstream commands/notifications/formats and test framing, output escaping, attach/capture race, resize, input, backpressure, reconnect, scrollback, clipboard and query replies. Include Windows ConPTY behavior and real vendor TUIs. Test Xanth's `TERM=xterm-256color` lesson, initial prompt readiness, pane liveness and unknown exit status. Test restrictive Job Objects and Task Scheduler-style host launch. Do not allow an experimental backend to change production selection.

Promotion requires no security or supported-function regression, a demonstrated reduction in shared integration code/duplicate behavior or a clear operational benefit, and exact-version reproducible deployment and rollback. Otherwise record the blocker and keep capture. Do not maintain three production backends simply because alternatives exist.

## 5. Execution sequence and release gates

### Gate A: finish the current release integration

Follow the existing history-preserving merge strategy into the approved integration branch. Use the actual fork and target SHA, not a moving main or an assumed release tag. Preserve source/rollback refs. Use the current per-file merge plan; take upstream shared logic and reapply only required platform behavior. Re-run the dry merge/semantic checklist and ownership audits.

Resolve the known semantic risks in the release record: psmux dead-pane format; relay curl/turn-end/context-guard Windows hooks; scheduled-run TCP header; confirmed Codex cancellation; app-server hook trust and sandbox override ordering; Codex home staging; Windows paths in web; desktop quit timeout; version checks; filesystem helper and Cursor degraded behavior. Add explicit #11495/#11606 preservation checks. No untested policy hook may silently appear supported. Existing release acceptance requirements take precedence over feature expansion.

### Gate B: small corrective batches

Reproduce P1/P2 candidates on the target. Fix verified release blockers first, otherwise use follow-up commits after a validated integration checkpoint. One logical defect per commit; include a focused fail-before/pass-after test, affected platform/contract, source attribution and rollback boundary. Keep shared hunks minimal and preserve POSIX. Avoid stacked conflict-heavy changes or speculative cleanup. Add tests in fork-owned files when practical, but do not duplicate or weaken upstream tests merely to move conflicts.

### Gate C: bounded terminal compatibility experiment

Run the backend conformance matrix on pinned versions. Produce an ADR with measured results, unsupported capabilities, implementation delta, maintenance cost and deployment impact. The decision may be to retain the current architecture; a successful experiment does not authorize immediate replacement. Do not block v0.23 delivery on this experiment.

### Gate D: upstream absorption and future releases

Prepare independent upstream-compatible patches, respecting existing PRs and attribution. Prefer generic fixes such as port binding, environment inheritance, safe shell discovery and narrow capability seams. Keep a patch ledger with source, rationale, tests, owner, shared paths, status and retirement condition. On each release check upstream absorption and remove redundant fork behavior. Use existing audit tooling rather than create a second register or workflow system.

## 6. Mandatory test and acceptance matrix

| Contract | Acceptance evidence |
|---|---|
| Windows executable resolution | Real native `codex.exe`; supported npm/pnpm/direct installs; readiness and app-server use correct binary; exact Unicode, multiline, quotes, spaces, `%`, JSON/TOML and restrictive tool flags survive. |
| Native vendors | Real Codex/Claude/Pi as supported: authentication, first turn, MCP, approvals/policy, files, attachments, interrupt, resume and reconnect; no WSL. |
| Terminal semantics | PowerShell 7/Windows PowerShell/CMD/verified Git Bash; cursor/device/color queries receive exactly one response where supported, no unintended input; ANSI, resize, bracketed paste, Unicode, keyboard, scrollback, reconnect, read-only and concurrent attaches. |
| Lifecycle and isolation | Normal close, host stop, runner crash, failed launch, dead retained pane, timeout and orphan reaper; live/foreign owner and unrelated processes survive. No falsely reported success or exit code. |
| Multi-instance | Distinct custom data/temp dirs and ports; host->runner->MCP propagation; concurrent relay traffic and authenticated control endpoints; one instance's cleanup never harms another. |
| Files and diagnostics | Binary CRLF/Ctrl-Z, invalid/reserved filenames, real junctions, hard links, substitution, ACLs, size bounds, partial creation, debug rotation, owned evidence. |
| Security and sandbox | Missing/wrong IPC token rejected; no credential leakage; tool/approval flags intact; unsupported enforcement fails closed; vendor sandbox selection preserved. |
| POSIX and compatibility | Linux/macOS upstream tests and existing API/WS protocol compatibility; preserve old/new peer behavior where supported. |
| Packaging | Windows wheel and CLI/desktop artifacts built from exact validated SHA; fresh install, upgrade, uninstall and rollback; provenance checks and manual GUI/vendor acceptance; signing status explicit. |

Test with actual Windows processes and the packaged executable, not only mocked `IS_WINDOWS` or successful imports. Report pass/fail/skip/deselected/collection errors, exact commands, OS/Python/vendor/mux versions, source SHA and artifact hashes. Use historical evidence only as historical evidence. No new unexplained failures; required Windows/security/real-vendor tests must pass before claiming support. Separate intentional unsupported capabilities from regressions.

## 7. Maintainability acceptance criteria

Use the existing `.github/scripts/ci/audit-windows-delta.py`, `audit-windows-contracts.py`, `audit-platform-markers.py`, owner register and integration records. Record comparable pre/post revisions and dry-merge reports. GitHub compare endpoints can truncate file lists; do not use partial API stats as whole-tree counts.

- No unexplained increase in shared production paths or conflict blocks for the same target. Any necessary new shared edit must have an owner, rationale, tests and upstream/retirement disposition.
- Minimize duplicated upstream orchestration and transport behavior; do not trade a smaller textual diff for hidden semantic coupling.
- Count tests, workflows, lock/version metadata, shared production and Windows leaf files separately. Preserve test IDs and meaningful coverage; do not optimize the metric by removing tests.
- For a fixed release pair, target fewer manually resolved semantic conflicts, fewer shared-file edits, and no new unowned overlap. If not achieved, document the reason and measured trade-off; no artificial numeric quota.
- Track upstream-absorbed patches removed, unresolved patch age, integration effort, failed merge/CI attempts and exact-SHA acceptance. Repeat at the next stable release using comparable measurements.

## 8. Deliverables, permissions and stop conditions

Deliver (1) exact source/target baseline and reconciliation matrix, (2) minimal patch plan with dependency/order/rollback, (3) updated ownership/contract evidence and merge metrics, (4) test and runtime reports, (5) terminal ADR, including a keep-capture outcome if warranted, (6) upstream contribution candidates and retirement conditions, (7) release handover listing residual risks and deferred work.

Read-only analysis and planning first. This PRD is not new authorization to push, dispatch CI, open PRs, merge main, publish releases, alter settings or bypass review. Honor the existing approved branch strategy and current permissions; the inspected record states Actions is disabled and manually triggered, with a five-round coordinated budget. Recheck the live ledger and permissions before any operation. Stop and report if a required security contract fails, the target/source SHA is ambiguous, unrelated work would be overwritten, a test cannot prove a required contract, or the approved budget is exhausted. No production promotion on incomplete evidence.

**Definition of done:** A validated native Windows release with equivalent or stronger supported behavior and security, fewer or explicitly justified shared-source changes, a repeatable upstream integration process, a documented backend decision, and a traceable route for retiring absorbed fork patches. Future releases should need less bespoke reconciliation, not merely fewer Git conflict markers.

## Source references

- [MP exact source](https://github.com/MusicPartner/omnigent/tree/06b3c4e2d816e2609a746ad51f816c3ae486a7b5) | [Isolation roadmap](https://github.com/MusicPartner/omnigent/blob/06b3c4e2d816e2609a746ad51f816c3ae486a7b5/docs/windows/WINDOWS-ISOLATION-ROADMAP.md) | [Integration record](https://github.com/MusicPartner/omnigent/blob/06b3c4e2d816e2609a746ad51f816c3ae486a7b5/docs/windows/RELEASE-INTEGRATION-0.23.md)
- [Xanth exact source](https://github.com/xanth/omnigent/tree/da3b0a719ce84ba7ec091c4ce4ca2720685a67fb) | [Upstream v0.23](https://github.com/omnigent-ai/omnigent/tree/033963227a3b54803ae00c5ef0f0f6fe97f5549d)
- [Xanth native terminal PR and tests](https://github.com/omnigent-ai/omnigent/pull/11590) | [Independent Windows runtime report](https://github.com/omnigent-ai/omnigent/pull/11590#issuecomment-6518636881) | [Terminal query fix](https://github.com/omnigent-ai/omnigent/pull/11495) | [Bridge roots](https://github.com/omnigent-ai/omnigent/pull/11606)
- [psmux control mode v3.4.0](https://github.com/psmux/psmux/blob/v3.4.0/docs/control-mode.md) | [RMUX](https://github.com/Helvesec/rmux) | [Xanth MSYS2 shim](https://github.com/xanth/omni-windows-tmux-msys2-shim)

All PR numbers above refer to `omnigent-ai/omnigent`. This handover is based on targeted static source inspection and reported tests as of 1 December 2026, not an exhaustive audit of every branch/commit or independent Windows execution. The psmux orphan gap and streaming reuse opportunity require runtime confirmation. No repository changes were made.
