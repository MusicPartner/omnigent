# Gate 0 implementation review — 2026-11-02

> Archived 2026-12-01. Historical record; superseded by [WINDOWS-ISOLATION-ROADMAP.md](../WINDOWS-ISOLATION-ROADMAP.md) and [RELEASE-INTEGRATION-0.23.md](../RELEASE-INTEGRATION-0.23.md). Do not use as current guidance.

## Source, authority and state

Actual Git preflight verified `omnigent-v020-isolation`, branch
`windows-parity/v0.20-isolation-p3-p5`, HEAD and live origin
`752eb023e82b40bb23b37d081c7e39b547815412`, and an empty index. The six
existing modified paths and untracked November handover were retained.
Protected launcher/Electron edits, README and handover are not publication
inputs. No runtime, workflow, package-manager configuration or dependency
changes were made by this review.

The user approved conservative keep/defer decisions with reason, owner and
reopening condition, and the exact same-v0.20 rehearsal below. Five additional
coordinated remote rounds replace the previous two remaining: **0/5 used**.
Earlier rounds remain historical. No push, dispatch or rerun occurred here.
Shared policy, APIs, native/signing defaults and security contracts remain
unchanged. F–I execution remains gated; this is not the complete F census.

**Gate 0 is still open.** The dispositions below are limited maintenance
decisions, not assertions that deferred defects, human checks or historical
semantic REVIEW rows are fixed. Remaining source/cleanup reconciliation and
the final gate review must be completed before freezing F's accepted source.

## Executed evidence

External root: `D:\Develop\Source\OpenSource\_AI\Omnigent\_evidence\v020-isolation-gate0-20261102`.

- `gate0-focused.xml`: **128 passed, 2 skipped**, 15.41s. Existing register,
  contract auditor, workflow preservation, backend launch, sandbox capability,
  Codex containment and routing/WS transport scenarios. Both skips require
  macOS Seatbelt; they are not Windows execution claims.
- `gate0-auth-checkout.xml`: **87 passed, 29 skipped, 2 failed**, 16.28s.
  Existing CLI auth, token mode, credential refresh, Windows content search
  and real checkout scenarios. This selection did not pass as a whole.
- Electron `omnigent_cli.test.js`: **48 passed, no skips/failures** against
  the preserved local auth-only edits, not the committed artifact's bytes.
- Actual child process with minimal PATH and disposable HOME/USERPROFILE
  verified configured-executable precedence. All eight fallback candidates
  are unsuffixed. Automatic `.exe` fallback was not established; no precedence
  or discovery correction is claimed.
- Existing boundary auditor: six Python leaves, two facade symbols, three
  frontend modules, no findings. Its first invocation refused an execution-only
  source argument in boundaries mode; corrected invocation passed. Static
  checks are not dynamic reachability or signature proof.
- Installed official Corepack shim at
  `C:\Program Files\nodejs\node_modules\corepack\shims\pnpm.cmd` resolves
  legitimate pnpm. Standard `pnpm exec prettier --check .` from `web` reached
  Prettier and exited **1**, reporting **1,469 files**. No shim was fabricated,
  no preflight bypass used, and no checkout rewrite performed. This is a
  reproducible failure, not formatter acceptance.

### Auth selection failures

`tests/cli/test_cli_auth.py::test_file_permissions` expects POSIX mode `0600`;
Windows returned `0666`. That result does not measure a Windows DACL and must
not be labelled a privacy breach or privacy acceptance.

`test_token_file_path_defaults_to_home_state_dir` sets HOME but not USERPROFILE;
Windows resolves the latter. The failed assertion compares paths without
reading/writing the resulting real-home token path. Do not run broader auth
experiments against real-user state. A separately reviewed fixture-portability
change must isolate both home variables and retain the original POSIX contract.

## Current-plan decisions and reopening conditions

| IDs | Decision and reason | Owner / reopen when |
| --- | --- | --- |
| #35 | COMPLETE at 752eb: downloaded CLI/desktop checks and raw startup/broad evidence accepted previously. Do not redispatch. GUI/signing/vendor acceptance is separate. | Release maintainer; reopen on affected package/source change. |
| C #8 | DEFER forwarding correction and neutral extraction: `%*` percent/ampersand failures remain known; a path-only API does not prove literal argv for each spawner. Preserve `create_exec_launcher(...)->str` and native/signing defaults. Consumer audit identifies ACP, Claude SDK, Codex worker/catalog, Goose, Kimi, Pi, Qwen and shared terminal plus public reexport; remaining cleanup/reachability reconciliation is open. | Launcher maintainer; reopen with explicit supported-argv/consumer contract and bounded behavior-change scope. |
| #13/#14 | DEFER publication and discovery changes. Local auth-only tests pass; full normal frontend gate fails. Configured-path control succeeds under minimal PATH, but automatic Windows executable fallback needs a genuine owned candidate reproduction. Daemon/cache locations stay distinct. | Electron maintainer; reopen after whole-web gate/reproducibility review and concrete discovery reproducer. |
| #16 | KEEP accepted Windows ASCII JSON/explicit UTF-8 transport; DEFER blanket encoding work. Implicit readers and ASCII-escaped JSON alone do not prove a corrupt roundtrip. | Structured-data owners; reopen on a named producer/reader pair with an ANSI-mode causal failure. |
| #25 | DEFER lock/privacy changes. Existing Windows token lock non-exclusion is recorded, not duplicate refresh/lost-update proof; atomic replace, cross-process exclusion and ACL privacy are distinct contracts. Newly observed POSIX-mode test failure is not DACL evidence. | Auth maintainer; reopen on synthetic competing-writer/refresh evidence and separately reviewed privacy contract. |
| #27/#36 | KEEP published scoped LF checkout contract; DEFER broad formatter/hook reproducibility completion. Official pnpm discovery is now resolved, but actual normal formatter fails 1,469 checkout files. No fake shim/mass rewrite or gate bypass. | Developer-tooling maintainer; reopen with clean owned checkout/input closure and legitimate frozen tooling that passes the unchanged standard gate. |
| #18 | KEEP existing backend/preparation seam; focused forwarding/lifecycle/environment tests passed. No second launch framework. | Terminal maintainer; reopen on concrete factory/cleanup/correlation regression. |
| #19 | KEEP shell/vendor leaves; DEFER versioned vendor/hook live acceptance. | Native harness maintainers; reopen on supported vendor/shell schema change or reproduced mismatch. |
| #20 | KEEP owned shutdown seams; DEFER remaining process identity/grace/live replacement audit. Stop, Interrupt and Quit stay distinct. | Process maintainers; reopen on owned identity/replacement reproducer. |
| #21 | KEEP mux/grid/control boundaries; DEFER raw/control/resize/reconnect manual acceptance. Captured grids are not raw streams. | Terminal attachment maintainer; reopen on supported capability mismatch; #29 separate. |
| #22 | KEEP existing locator/cache seam; current focused routing/WS tests pass. DEFER real network/auth acceptance rather than add another abstraction. | Runner transport maintainer; reopen on concrete route/auth/close-ownership gap. |
| #23 | KEEP shared grants/traversal policy and existing path leaves; DEFER complete UNC/reparse/volume matrix and race-security claims. | Host/filesystem maintainer; reopen on supported path failure or separately scoped handle-safe work. |
| #24 | KEEP private attachment leaves; DEFER real vendor reads/volume acceptance. No mock-to-vendor inference. | Attachment maintainer; reopen with isolated supported vendor/volume acceptance scope. |
| #26 | KEEP explicit Job Object containment/refusals; focused capability tests pass. DEFER new filesystem/network isolation. | Sandbox maintainer; reopen on concrete capability mismatch or separate #30 project. |
| #28 | KEEP Electron ownership/origin/update boundaries; DEFER live Quit/updater/origin acceptance. Development ZIP is not production readiness. | Electron maintainer; reopen with isolated human acceptance or reproduced boundary gap. |
| #1/#17/#32/#34 | KEEP current source-labelled register, static/executed-test auditors and accepted startup evidence; DEFER blanket semantic REVIEW/dynamic reachability closure. Historical ledger remains 282 pending, 45 review-pending, 1 excluded. | Integration/CI maintainer; reopen individual rows on exact-target evidence or changed consumer/skip selection. |
| #29–31 | Separate capability/security/distribution projects, not maintenance Gate 0 implementation. | Relevant platform/security/distribution owners; separate approval and support requirements. |

## E #37: bounded same-v0.20 characterization

Executed existing read-only delta tool with previous upstream
`d43340fec4e7d2d767f319d715e84aa82f4d1bc8`, accepted fork
`752eb023e82b40bb23b37d081c7e39b547815412`, and approved exact upstream
`bfd8ab5624e34aa72c01fb451e11c2a0e1aae3ee`. Actual merge base is the latter.
No merge, checkout, replay or future release integration was performed.
`same-v020-rehearsal.json` records refs and the current local map as input;
the map's local status reconciliation is not attributed to committed source.

| Metric | Observed value / limitation |
| --- | --- |
| Previous-stable cumulative paths | 1,596; includes imported upstream, not Windows-only changes. |
| Mapped / unmapped cumulative paths | 155 / 1,441; unmapped means review, not missing features. |
| Upstream-target overlap reviews | 1,262 path-level candidates, not semantic conflicts. |
| Exact-stable residual paths | 453; neither Windows-only nor a complete point inventory. |
| Selected hot-owner added/deleted lines | sandbox 16/6; inner terminal 25/16; terminal registry 23/16; committed Electron CLI 4/2; fork workflow 850/0. |
| Boundary checks | 6 leaves / 2 facade symbols / 3 frontend modules, no findings; bounded static scope. |
| Behavioral verification | Focused 128 pass / 2 macOS skips; separate auth/checkout selection has two failures. |

This establishes a reproducible same-target baseline, not measured future-release
conflict reduction, whole-plan correctness or time savings. #37's execution
component is complete within that explicitly bounded characterization; its
scorecard remains an input to the final Gate 0 review. F/I may compare the same
input closure later; they must not call this the complete census.
