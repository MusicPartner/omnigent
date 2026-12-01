# Handover: v0.23 Windows integration and upstream-compatibility plan (2026-12-01, session 2)

Use this as the opening prompt for a new agent session. It supersedes
`HANDOVER-v0.23-INTEGRATION-2026-12-01.md` (session 1) for current state; that
file remains valid history.

**First actions for the new agent:**
1. Read `.claude/skills/omnigent-release-integration/SKILL.md` and its
   `references/windows-lessons.md` (updated this session).
2. Read `AGENTS.md` (repo root), then this file fully.
3. Verify state: `git branch --show-current` = `windows-parity/v0.23-integration`,
   `git rev-parse HEAD` = `e9d562e00…` (or later), `git status --short` empty.
4. Check fork CI round 7: `gh run view 46722002762 -R MusicPartner/omnigent`.
5. Continue at **§9 Next recommended action**.

---

## 1. User directives in force (do not violate)

- **Primary objective:** make future upstream Omnigent release integrations as
  easy, predictable and low-risk as possible while keeping reliable **native
  Windows (no WSL)** support. Success = how little fork-specific engineering each
  upstream release needs, *not* how much of Xanth's code we adopt.
- **Models:** bulk/cheap work → sub-agent `Claude Haiku 5.5 (copilot)`
  (user name `github-copilot:claude-haiku-5.5`); complex work →
  `Claude Sonnet 5.5 (copilot)` (`github-copilot:claude-sonnet-5.5`). Use these
  exact selector strings. Always verify sub-agent diffs yourself; sub-agents have
  previously returned wrong conclusions and partial edits.
- **Validation:** GitHub Actions is the main validation. Dispatch **manually**
  (`gh workflow run <file> -R MusicPartner/omnigent --ref windows-parity/v0.23-integration`).
  Do not add push/schedule triggers. Keep local tests minimal and focused.
  Dispatch only the affected workflows per round.
- **Single checkout:** `D:\Develop\Source\OpenSource\_AI\Omnigent\omnigent`.
  No extra worktrees unless a simultaneous baseline run is required (then remove
  it, `cmd /c rmdir` its `.venv` junction first). Scratch → `..\_evidence\<topic>-<date>\`.
- **Never:** PR or promotion to `main`, WSL, force-push/history rewrite,
  `--no-verify`, terminating processes you did not start, killing psmux servers
  you do not own (`kill-server -a` is forbidden).
- **PRD work mode:** the PRD task was "read-only investigation first; present
  findings and plan for approval **before modifying production code**". The
  investigation is done and the assessment is presented. **Batch B (below) is
  NOT yet approved.** Only v0.23 integration fixes have been applied.
- **AGENTS.md:** no browser verification (no Playwright/screenshots) unless the
  user explicitly asks; comments short and scenario-focused; reuse helpers;
  reference policy (generic names/domains) applies to all new text.
- **Engineering constraints from the PRD request:** no blind merge/cherry-pick
  of Xanth; no speculative abstractions or large rewrites; never weaken
  security, remove working functionality, suppress legitimate failures, or hide
  coupling to reduce conflict counts; preserve Linux/macOS behaviour; small,
  independently reversible commits; reuse existing isolation/integration tooling.

## 2. Repository state (verified at handover)

| Item | Value |
| --- | --- |
| Branch | `windows-parity/v0.23-integration`, pushed, HEAD `e9d562e00` |
| Merge commit | `0086c554b` (parents `06b3c4e2d` isolation tip, `033963227a3b` upstream v0.23.0) |
| Isolation branch | `windows-parity/v0.20-isolation-p3-p5` @ `06b3c4e2d816e2609a746ad51f816c3ae486a7b5` (rollback ref) |
| Upstream refs | `refs/upstream-release/v0.23.0` = `033963227a3b54803ae00c5ef0f0f6fe97f5549d`; v0.20.0 = `bfd8ab5624e3`; actual merge base `82e771b99df2` |
| Xanth refs (read-only, fetched this session) | `refs/xanth/*` — 11 branches incl. `feat/windows-host/native-terminals` @ `da3b0a719` |
| Working tree | clean; 1 worktree; 2 local branches; no stashes |
| Remotes | only `origin` (fork). Upstream is not a remote; tags live in `refs/upstream-release/*` |

Commits after the merge (oldest → newest):
`516a0a08d` ci v0.23 profile · `96c7b75a5`, `5ca99c923`, `57d310f96` reference-policy text ·
`e20189db6` hook test alignment / manual CI · `7cd8ef45c` session-1 handover ·
`b2b2d2411` contract-node expansion + TCP scheduled-run header ·
`41bd4cfa2`, `016435597` launch fake + picker assertion ·
`269a69ccb` paste payload test · `c2e831592` **fix** Pi gateway timeout type ·
`9a77c9590` portable Codex/Pi tests · `bb905e76f` mock-queue isolation + shutdown/spill fakes ·
`cecee1a4c` **fix** os_env bounded read without `O_NONBLOCK` ·
`fd14b08ba` broad Windows sweep tests · `e9d562e00` docs/lessons.

## 3. CI history (all manual dispatch)

| Round | SHA | Runs | Result |
| --- | --- | --- | --- |
| 1 | `e20189db6` | fork 46653953774, lint 46653979346, integration 46653985488, e2e 46653991408, e2e-ui 46653998082, docker 46654005952 (`publish=false`) | Lint/Integration/E2E/Docker **green**; fork: contract-node check; UI: 4 fails |
| 2 | `b2b2d2411` | fork 46657595382, lint 46657601439 | lint green; fork: launch fake missing `to_thread` |
| 3 | `41bd4cfa2` | fork 46661810372 | paste payload `b"hello\r"` → v0.23 `b"hello"` |
| 4 | `269a69ccb` | fork 46662946742 | contracts green; portable Codex/Pi group drift (Linux 4 err; Windows 27 F + 13 E) |
| 5 | `9a77c9590` | fork 46670930828 | portable group green; spill + shutdown-CLI fakes |
| 6 | `bb905e76f` | fork 46675781174, e2e-ui 46675787975 | **all release test groups green on both OS**; remaining: Linux focused-integration 1 test, Windows broad sweep 13 F + 36 E; UI only upstream-red side-chat |
| 7 | `e9d562e00` | fork **46722002762** | **IN PROGRESS at handover** (contracts green; compatibility jobs running) |

Not re-run since round 1 (their input closures changed only by tests/CI/narrow
Windows code): Lint (re-run green in round 2), Integration, E2E, Docker. Rerun
them once on the final SHA before claiming final-SHA acceptance.

Evidence (logs/JUnit/triage) under
`D:\Develop\Source\OpenSource\_AI\Omnigent\_evidence\v023-integration-20261201\`:
`ci-round1..ci-round6\`, `prescan\SUMMARY.md`, `post-merge-checklist.md`,
`triage-ui-unit.md`, `ci-round4\triage-report.md`, `ci-round6\triage-report.md`,
`ci-round6\broader\broader-windows.xml`, `psmux-probe\`.

## 4. Fixes made this session (what and why)

Production (all narrow; POSIX unchanged):
- `omnigent/server/windows_runner_transport.py::build_tcp_runner`: adds
  `event_hooks={"request": [add_scheduled_run_header]}` like upstream UDS/TCP clients.
  Test: `tests/server/test_windows_runner_transport.py::test_build_tcp_runner_adds_scheduled_run_header_hook`.
- `omnigent/inner/pi_windows_auth.py` + append-only wrapper in `pi_executor.py`:
  new `timeout_error_type`; Windows raises `_GatewayAuthTimeout` on helper
  timeout so v0.23's reuse-unexpired-token fallback works. Test:
  `tests/inner/test_pi_windows_auth.py::test_timeout_raises_the_distinct_timeout_type`.
- `omnigent/inner/os_env.py` (~line 1371, shared upstream file, 2-line change):
  bounded regular-file read uses `os.O_RDONLY | getattr(os, "O_NONBLOCK", 0)`
  instead of refusing when `O_NONBLOCK` is absent (Windows lost the "original"
  content of native-harness file edits). **Upstream contribution candidate.**

CI tooling:
- `.github/scripts/ci/compare-contract-nodes.py` + fixture
  `.github/scripts/ci/fixtures/contract-nodes.0339.json`: the v0.23 profile
  accepts only pinned parametrized expansions of baseline contract nodes
  (v0.23 split `test_launch_replaces_stale_running_entry` into 4 ids, #12578).
  Other profiles keep the exact `git diff --no-index` check. Tests in
  `tests/scripts/test_fork_release_tooling.py`.

Tests (reconciled with v0.23 on Windows; guarantees preserved, no blanket skips):
`tests/inner/{conftest.py (short_tmp_parent, set_disabled_mcp_server fixture), test_model_signer_lifecycle.py (_Signer public_dir default), test_codex_executor.py, test_codex_worker_containment.py, test_databricks_executor.py, test_pi_executor.py, test_pi_settings.py, test_terminal.py, test_codex_native_executor.py, test_acp_executor.py, test_claude_sdk_executor.py, test_claude_sdk_mcp_error_flag.py, test_os_env_launch.py, test_pi_mcp.py, sandbox/test_tcp_egress.py (posix_only on 19 broker tests; 52 parser cases still run)}`,
`tests/host/{test_windows_shutdown.py, test_windows_shutdown_cli.py}`,
`tests/harnesses/claude_native/test_claude_native_bridge.py`,
`tests/e2e_ui/start_session/test_windows_workspace_picker.py` (aria-label assertion),
`tests/e2e_ui/sessions/test_native_clear_keeps_project_and_title.py` (`reset_mock_llm`).
Platform-marker audit (`audit-platform-markers.py --baseline-sha 033963227a3b…`) passes;
`tests/inner/test_pi_executor.py` is decorator-hash pinned — do not add decorators there.

Docs updated: `docs/windows/RELEASE-INTEGRATION-0.23.md` (checklist ticked, rounds 0–7,
failure classification table), `.claude/skills/omnigent-release-integration/references/windows-lessons.md`.

## 5. Known issues / open items

| Item | Status |
| --- | --- |
| E2E UI `test_native_codex_side_chat_*` (desktop+mobile) | Fails identically in **upstream's own nightly** (e.g. run 46613291803, 6 consecutive nights). Pre-existing upstream; not gating. Do not weaken. |
| Lint/Integration/E2E/Docker on final SHA | Need one re-dispatch on the final SHA |
| Electron/CLI artifacts | Built only after fork run is green (jobs "Build and install Windows artifact (omni.exe)", "Build Windows desktop artifact") — download & verify |
| Human acceptance | Not done (see §8 A6) |
| `docker-build.yml` `image_tag` default `0.20.0.mp` | stale; bump/clear later |
| Local env limits (not CI) | No symlink privilege (WinError 1314) on this machine; `printf` missing unless Git `usr\bin` on PATH |
| `mcp_disabled_servers.set_disabled` | POSIX-only (fcntl) upstream; disabling MCP servers cannot be persisted on Windows (feature gap; candidate Windows lock via `msvcrt.locking`) |
| `pi_mcp._write_private_file` | relies on inherited ACLs on Windows (observation) |
| Upstream web `ChatMarkdown.tsx`, `WorkspaceMarkdownImage.tsx` `startsWith("/")` | Windows paths not linkified (cosmetic) |

## 6. PRD investigation results (deliverables for approval)

Input PRD: `docs/windows/MusicPartner_Windows_Upstream_Compatibility_PRD.md` (tracked).
Full outputs (outside repo, not committed):
`D:\Develop\Source\OpenSource\_AI\Omnigent\_evidence\prd-review-20261201\`
- `ASSESSMENT.md` — **main deliverable**: PRD corrections, matrix summary,
  target architecture, fork-modification inventory, prioritized plan,
  integration-effort impact, migration/rollback, recommendation.
- `reconciliation-matrix.md` — row per PRD item + Xanth contribution with file:line evidence.
- `terminal-lifecycle-report.md` — 14-stage lifecycle table (upstream vs fork psmux vs Xanth vs control-mode feasibility), silent incompatibilities S1–S13, orphan analysis, control-mode experiment design (§8).
- `inventory/SUMMARY.md`, `fork-delta-v023.csv` — 118 changed production files vs v0.23: 41 fork-only (+5,381), 77 shared (+2,102/−747, 431 hunks; 35 inline `IS_WINDOWS` branches; 44 not in any ownership register).
- `xanth/*.diff|log|stat`, `upstream-prs/pr-<N>.json` — raw inputs.

### Key verified findings (code-read, file:line in reports)
- psmux terminals are **never orphan-swept**: no `owner_claim.write_owner_claim` in `PsmuxTerminalMuxBackend.create` (`omnigent/terminals/psmux.py`); sweep requires `tmux` + `tmux.sock` (`inner/terminal.py:1004-1070`).
- `TerminalInstance.close()` issues `kill-server` only if `running or socket_path.exists()` (`inner/terminal.py:~2201`); `psmux.sock` is never a file → retained-dead-pane servers leak.
- Pane reaper probes hard-coded target `"main"` (`runner/app.py:9514,9534`); psmux targets are `omnigent-<name>-<key>-<hash>` → two busy signals never fire on Windows. (`hash(Path)` is per-process randomized but the target is persisted via `write_tmux_target`, not recomputed elsewhere.)
- 10 native harnesses hard-code `["tmux", ...]` (cursor, devin, goose, hermes, kimi, kiro, qwen, opencode, pi, antigravity; codex wrapper preflight `codex_native/main.py:3368`, `process_registry.py:471`). Works only via psmux's `tmux.exe` alias (verified present: winget psmux 3.4.0).
- psmux launch bypasses upstream `_launch_impl`: scrollback, lockdown options, start-on-attach, `fork: true`, sandbox/egress brokers, clipboard bridge silently dropped.
- `SO_REUSEADDR` set unconditionally: `cli.py:4660`, `host/local_server.py:970` (Windows port aliasing risk). Fork Claude bridge `bridge.py:1437` is non-reuse on all OSes.
- TEMP/TMP missing from `_RUNNER_ENV_ALLOWLIST` (`host/connect.py`) and `_platform.WINDOWS_ENV_PASSTHROUGH`.
- `cli.py:4060` forces `PYTHONUTF8=1` on every OS and overrides user value.
- Fork `os_env.py:639-641` `elif IS_WINDOWS: self._tmpdir = create_private_tmpdir()` now redundant (upstream #13957 lazy creation).
- psmux 3.4.0 verified locally (private `PSMUX_DATA_DIR`, cleaned up): v0.23 single-call `list-panes -F ... ; capture-pane` works (live `0 0`, retained dead `1 0`, missing target rc 1); exit status placeholder (exit 37 shows 0).
- Integration cost driver: **138 upstream test files modified by fork (4,430 churn lines)**; 9 of 13 post-merge commits and ~60 CI failures were test drift; only 2 product defects (both silent semantic drift in Windows paths).

### Upstream PR states (omnigent-ai/omnigent)
Merged & in v0.23: #11606 (bridge data dir), #11495 (terminal query replies), #4475 (tzdata).
Closed by stale bot (not merit): #11590 (Xanth native terminals), #11591–#11595.
Open: #11596 (runner TEMP), #11597 (helper scratch dir — superseded by upstream #13957), #11598 (exclusive port binds), #11609 (attachments), #10934 (TEMP/TMP), #8660 (Git Bash), #5852 (daemon stdio).

### Dispositions
- **Upstream-covered:** #11606, #11597/#5852 tmpdir, #4475, Xanth IPC auth (#1109/#1236), Xanth idle-exit (#559), `windows-native-support`.
- **Keep ours (stronger):** #11591 diagnostics, static `.cmd` resolvers (`pi_windows.py`, `codex_windows.py`, `claude_windows.py`), handle-relative `windows_attachments.py`, `.cmd`/native exec launcher, cmd.exe agent shell (#8660), presence-gated readiness.
- **Adapt (small):** exclusive binds, psmux orphan sweep, TEMP/TMP, user-shell inventory, lifecycle reader (via `windows_attachments` primitives), PYTHONUTF8, TERM (after test).
- **Defer:** Claude debug capture (P2-03), Codex startup-prompt readiness (X-05), control mode (experiment).
- **Rejected approaches (and why):**
  - Xanth node `.cmd` shim **probe** — executes PATH `.cmd` with full env/secrets and `NODE_OPTIONS`, before sandbox filtering, on the event loop.
  - Xanth uncontained Claude SDK CLI under `windows_jobobject` — drops launcher containment.
  - Xanth path-based attachments (`lstat`+`samestat`) — TOCTOU; ours is handle-relative.
  - Xanth unconditional `or IS_WINDOWS` orphan sweep / kill — kills without proof of owner death; ours is claim-gated (extend to psmux instead).
  - RMUX or MSYS2 tmux as production multiplexer — RMUX needs unreleased patches (#11590 comment), MSYS2 adds Cygwin semantics; keep psmux.
  - Switching to control mode now — at least 3 likely breaks on psmux 3.4.0 (`-f /dev/null -C attach -f ignore-size` argv; `refresh-client -C WxH` vs documented `w,h`; `query_replies` probe needs `/bin/sh`; backslash escaping in `%output` unverified).
  - Blind merge/cherry-pick of Xanth branches; duplicate upstream PRs.
  - Loosening exact contract-node diff (used pinned-expansion fixture instead).

## 7. Target architecture (proposed, in ASSESSMENT.md §3)

Upstream-owned (no fork edits): terminal registry, `TerminalInstance` lifecycle,
control bridge, query replies, pane reaper, hook policy, readiness policy,
settings/auth/approval semantics, web protocol.
Windows-owned leaf modules behind seams: `native/mux.py` (mux argv), 
`terminals/psmux.py` + `backend.py` (`TerminalMuxBackend`), `capture_bridge.py`
(attach transport), `windows_exec_launcher.py` + `*_windows.py` resolvers,
`windows_hooks.windows_hook_settings` (single post-pass), `windows_attachments.py`,
`windows_runner_transport.py`, `windows_entry.py`.
Rule: a shared upstream file may only carry (a) append-only rebinding at module
end, (b) one call into a Windows leaf, or (c) a generic portability fix proposed upstream.

## 8. The plan (complete; nothing dropped)

### Phase A — finish v0.23 integration (current)
| # | Task | Status |
| --- | --- | --- |
| A1 | Fix contract-node check; CI rounds 1–6 | done |
| A2 | Post-merge semantic checklist (`RELEASE-INTEGRATION-0.23.md`) | done (2 items remain: psmux/readiness test rerun = round 7 Windows job; reaper `"main"` follow-up → B2) |
| A3 | Fix Pi timeout + os_env read defects | done |
| A4 | Fork CI round 7 green — run **46722002762** on `e9d562e00` | **done**: all 6 jobs green; broad sweep 5,641 tests, 0 failed, 0 errors |
| A5 | Re-dispatch Lint, Integration, E2E, Docker (`-f publish=false`) once on final SHA; download CLI + desktop artifacts from green fork run; verify versions/source SHA/provenance (existing verifiers `.github/scripts/ci/verify-windows-bundle-provenance.py`, `verify-windows-desktop-provenance.py`) | **done** on `4de5a24df`: lint 46728294207, integration 46728299544, e2e 46728305169 (shard 4 flaky, green on rerun), docker 46728313599; artifacts verified (see the record) |
| A6 | Human acceptance on Windows (user): install/launch artifacts; Claude native + Codex native session; two-pane short/multiline/20 KB paste; Stop then follow-up; file edit shows original content (`cecee1a4c`); hooks fire; desktop Quit leaves CLI alive | not started |
| A7 | Final records: `RELEASE-INTEGRATION-0.23.md` validation/artifact/human tables, `docs/windows/README.md`, `WINDOWS-ISOLATION-ROADMAP.md`, `/memories/repo/windows-parity-handover.md`, skill lessons | partially (rounds & failure table done) |

### Phase P — PRD
| # | Task | Status |
| --- | --- | --- |
| P1 | Investigation + assessment | done (§6) |
| P2 | **User approval of Batch B** (as listed or adjusted) | **approved 2026-12-01: B1–B6 and B8, same branch** |

### Phase B — corrective batch (after A4 green and P2 approval; one defect per commit, fail-before/pass-after test, Windows-gated, POSIX unchanged)
| # | Change | Files | Test | Risk |
| --- | --- | --- | --- | --- |
| B1 | psmux owner claim + sweep (`psmux -S <exact path> kill-server`), always attempt kill in psmux `close()` | `terminals/psmux.py` (+ sweep hook seam) | crash → sweep reaps owned psmux; foreign owner preserved (private `PSMUX_DATA_DIR`) | low, leaf |
| B2 | Reaper uses `instance.tmux_target` (fallback `"main"`) | `runner/app.py` (2 lines; upstreamable) | unit test with non-`main` target | low |
| B3 | TEMP/TMP to runner | `_platform.WINDOWS_ENV_PASSTHROUGH` | extend connect allowlist test | low |
| B4 | Windows exclusive binds; restore POSIX reuse in Claude bridge | `cli.py`, `host/local_server.py`, `claude_native/bridge.py:1437` | occupied-port tests | medium (shared) — coordinate with Xanth #11598 |
| B5 | `PYTHONUTF8` Windows-only `setdefault` | `cli.py:4060`, `tests/cli/test_host_daemon_env.py` | updated test | low |
| B6 | Retire `os_env.py:639-641` elif | `inner/os_env.py` | sandbox:none Windows helper test first | low |
| B8 | Move fork assertions out of upstream test files into sibling `*_windows.py` tests | tests | collected-ID parity | low risk, **highest ROI** |

Session 3 status: B1 `0b9824742`, B2 `b6674b445`, B3 `736e10435`, B4 `f455ffc75`, B5 `23ef2c6e9`, B6 `ef40dc69c`, B8a `2425f03f9`, B8b `a2f54d363` (marker registry), CI `3b8ff265d`. Details: the Batch B section of `RELEASE-INTEGRATION-0.23.md`. B8 continues with the remaining fork-edited upstream test files (inventory `_evidence/batch-b-20261201/b8/`).

### Phase C (after B)
- B7: route all literal `["tmux", ...]` in native harnesses through one `native/mux` helper (prefer proposing an upstream `mux_program()` seam).
- Upstream contributions: `os_env` O_NONBLOCK fix, reaper target, exclusive binds (with Xanth #11598), TEMP/TMP (#10934/#11596 — comment/co-author, no duplicates), Windows user-shell inventory.
- Register the 44 unregistered shared files in `docs/windows/WINDOWS-INTEGRATION-MAP.json`.

### Phase D (bounded, non-blocking)
psmux control-mode experiment per `terminal-lifecycle-report.md` §8 (Phase 0/A/B ≈ 2 h, C 30 min).
Promote only as opt-in behind the existing `backend_name == "psmux"` branch
(`runner/resource_routes.py:1076`, `server/routes/terminal_attach.py:314`) if
≤ 5 small patches outside `control_bridge.py` and all gates pass; otherwise
record "keep capture".

### Deferred
P2-03 Claude debug capture on Windows; X-05 Codex startup-prompt readiness;
`set_disabled` Windows lock; stale Docker `image_tag`.

### Measurement for future integrations
Dry-merge conflict count (`measure-conflicts.ps1`), post-merge test-fix commits,
`grep '["tmux"'` outside `native/mux.py` = 0, shared-file count, unregistered
shared files, CI rounds per release.

## 9. Next recommended action (updated session 3)

1. Check the Batch B CI round dispatched on the pushed tip (fork-release-ci and lint; see the record's budget table for the run IDs). Fix only failing tests or leaves.
2. Continue B8 from the inventory (MOVE-PARTIAL files; `test_terminal.py` psmux block first), then B7 (one `native/mux` helper for literal `["tmux", ...]`), then a Xanth review pass: confirm each Xanth idea in `prd-review-20261201/reconciliation-matrix.md` is adopted, kept-ours or rejected with a reason.
3. After the remaining code work: Integration and E2E once on the final SHA, then A6 human acceptance and A7 records.

## 10. Environment notes

- Hook/commit env (PowerShell):
  `$env:PYTHONUTF8='1'; $env:UV_NO_SYNC='1'; $env:PATH="$env:APPDATA\Python\Python313\Scripts;C:\Program Files\Git\bin;$PWD\.venv\Scripts;C:\Program Files\nodejs\node_modules\corepack\shims;$env:PATH"; $ErrorActionPreference='Continue'`
  then loop `git add` + `git commit -s` up to 3 times (line-ending hook fails the
  first attempt by design). Never `--no-verify`.
- uv ≥ 0.13.4 required: `$env:APPDATA\Python\Python313\Scripts\uv.exe` (0.13.10).
- Local pytest: `.\.venv\Scripts\python.exe -m pytest <nodes> -n 0 --reruns 0 -p no:cacheprovider -q`;
  remove stray `C*pytest-of-*` folders at repo root afterwards.
- CI does **not** set `PYTHONUTF8`; reproduce encoding issues with it unset.
- `git status` may show LF/CRLF-only `M` entries; check `git diff --ignore-cr-at-eol --name-only`.
- Terminal output compression hides git diff lines; write to a file and read it.
- psmux probes: private `PSMUX_DATA_DIR`, `PSMUX_NO_WARM=1`, own `-S` path, kill only that path.
- Sub-agents (Explore) have no terminal; give them exported files.

## 11. Memory and history

- Repo memory: `/memories/repo/windows-parity-handover.md` (top lines current).
- Session transcript (only needed for fine detail; this file is self-sufficient):
  `c:\Users\keivan.kechmiri\AppData\Roaming\Code\User\workspaceStorage\ee4d992436f7ec12c60b4f31f2321b55\GitHub.copilot-chat\transcripts\609f8157-def4-4db5-a910-6575eca22957.jsonl`.
- Previous handover: `docs/windows/HANDOVER-v0.23-INTEGRATION-2026-12-01.md`.
