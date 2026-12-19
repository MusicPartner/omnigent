# RC.4 baseline from RC.3 live checks

Wave 0: W-212/270/292/357/469/476/485/486. Static review of the supplied 0219 excerpts against `dcae0903d7`. Paths below are relative to `omnigent/`. No reruns. Numbers follow FAIL order within each log.

| Run | Passed | Failed | Skipped | Flaky | Load timeout | Environment | Known test gap | Confirmed product bug |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Local | 332 | 3 | 18 | 0 | 0 | 1 | 2 | 0 |
| Remote | 281 | 22 | 25 | 0 | 16 | 1 | 5 | 0 |

These are failure stages, not clearance to ship. Load timeout means a deadline expired, not proof of saturation. Known test gap means the check lacks evidence to distinguish the outcomes below. Skip names and reasons were not supplied. No excerpt shows a failed Azure DevOps service request.

## Failures common to both runs

- **L1/R4 `azuredevops:settings` | Environment (provisional).** Enforced and pinned, one host counted, but no match for the selected host. Pin metadata and host summary are separate (`_fork/central_settings/routes.py:67-75`). Only online connections enter the list; the summary includes individual exceptions, not successful rows (`_fork/central_settings/host_status.py:89-118`). A healthy sole host can yield zero exceptions. Check the selected ID against the paged endpoint (`routes.py:102-123`) before calling it disconnected. The excerpts cannot distinguish an absent host from a lookup error.
- **L2/R5 `azuredevops:privacy-env` | Known test gap.** Both telemetry and error reporting switches equal `1`. The unset updater switch is not part of the fork's Claude SDK pair (`_fork/outbound_privacy.py:24-27,55-62,101-113`); a separate native path sets all three (`harnesses/claude_native/main.py:1125-1131`). The effective setting resolves in the host process (`_fork/outbound_privacy.py:35-48`). An unspecified expectation and truncated values cannot establish a privacy violation or prove enforcement.
- **L3/R19 `guardrails:detect_loop-repeat-asks:lc-claude-sdk` | Known test gap.** `BLOCKED` at 35/100 s with zero asks and hook replies is not a policy decision. The evaluator counts matching tool and argument hashes within a window (`policies/builtins/safety.py:214-242`); read-only polls such as `TaskOutput` bypass it (`_fork/loop_guard_polling.py:17-43`). Neither excerpt establishes enough eligible repeats.

## Remote only

### Load timeout: eight session creations

R11-R18 are `guardrails` checks on `lc-codex-sdk`, respectively `pii-se_orgnr`, `pii-se_phone`, `pii-email`, `pii-all-categories`, `pii-attachment`, `request-policies`, `working_dir`, `worktree_guard`.

Each received HTTP 400 on the same host before a turn. Workspace validation waits five seconds for a stat reply, raises a validation error and removes the pending request (`server/routes/_workspace_validation.py:85-92,139-162,278-286`). These are not eight policy verdicts. The timeout does not locate the delay in the host or transport.

### Load timeout: eight unfinished turns

For each row, `runner/resource_registry.py:1066-1067` marks turn start as running; `runner/app.py:574` treats that as in flight. `entities/conversation.py:325-328` describes the last observed status. The checker deadline is not a product completion event or proof of continued progress.

| ID | Check | Result at deadline, not a demonstrated defect |
| --- | --- | --- |
| R2 | `policies:max_tool_calls:codex` | Running at 636 s; no counter verdict. |
| R3 | `policies:shell_variables:codex` | Running at 652 s; no shell decision. |
| R7 | `fileio:seed` | All five fixtures missing while seed timed out; no encoding comparison. |
| R8 | `guardrails:detect_loop-repeat-asks:codex` | Running at 317 s with no asks; unlike L3/R19, no final reply. |
| R9 | `guardrails:worktree_guard-relative-path-allowed:codex` | Running with no file or reply; no denial shown. |
| R20 | `images:agent-reads-zip:codex` | Running at 319 s; no archive result. |
| R21 | `workspace:multi-repo` | Running at 310 s; no completed multi-repository operation. |
| R22 | `worktree:repo` | Setup timed out with no entries or worktrees; no completed repository fixture. |

### Known test gaps: three other outcomes

- **R1 `policies:blast_radius:codex`.** Folder setup failed after 629 s. Duration alone is not a timeout. The policy evaluates the actual command and allows unmatched commands (`policies/builtins/orchestration.py:533-556`). No command, verdict or filesystem error identifies why setup failed.
- **R6 `copilot_effort:copilot-cli`.** First turn failed despite recorded `high` and zero reported errors. `_fork/copilot_acp_effort.py:64-81,93-118` checks offered levels, can return without sending a change and separately handles RPC errors. Stored intent proves neither effective selection nor successful completion. The failed predicate is missing.
- **R10 `guardrails:worktree_guard-relative-path-allowed:copilot-cli`.** `NOT CREATED` and no file, but no attempted path or decision. Windows derives write events from patches and shell commands (`policies/windows_wrappers.py:447-478`); the guard checks actual paths before allowing (`policies/builtins/orchestration.py:738-776`). A requested relative path does not prove the tool supplied one.

## Ranked RC.4 fixes

1. **Blocker for coverage | Fork extension.** Limit concurrent remote turns per host. Check host readiness before the batch; retry only confirmed pre-session stat timeouts once after recovery. Record setup, last progress and terminal status separately. Do not replay running writes. Require completed results for all 16 timeouts.
2. **Should-fix | Fork extension.** Match the session host using the paged list, distinguish absent from unsupported, and assert the effective privacy contract for the selected launch path. Report unspecified expectations separately. Do not change updater behavior to satisfy a telemetry check.
3. **Should-fix | Fork extension.** Pre-create and verify the folder independently. Record eligible repeat counts, write path class and structured policy outcomes without raw arguments. Separate advertised, requested and acknowledged effort from turn completion. Fail on contradictory decisions; mark missing stimuli inconclusive.
4. **Minor, conditional | Upstream PR.** If isolated stat deadlines recur, add timing at request dispatch and reply receipt to distinguish send delay from reply wait. Keep validation intact. No evidence here justifies relaxing policy rules or extending the global timeout.
