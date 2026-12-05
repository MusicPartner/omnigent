# Windows integration status (2026-12-05)

Status of the Windows fork on `windows-parity/v0.24-integration` against upstream `v0.24.0`, after
the 2026-12-04 review and the 2026-12-05 policy audit. Audience: the fork maintainer deciding what to fix next and what to propose
upstream. Details live in [OPEN-WORK.md](OPEN-WORK.md) and [HANDOVER-CURRENT.md](HANDOVER-CURRENT.md).

## 1. Where we are

- Native Windows works end to end: Claude Code, Codex, Copilot (SDK and ACP) and other harnesses run
  in psmux-backed terminals with tmux control-mode attach, MCP tools and approvals, file browsing,
  resume after restart, and an MSI or `setup.exe` install with self-update.
- The integration goal (each upstream release merges easily) is largely met in production code:
  Windows behaviour sits in fork leaf modules attached through the patch registry, with fingerprints
  that fail loudly when upstream changes a wrapped function.
- CI rounds used: 29 of 50. Round 26 (`c2c85d09b`) is the source of release `0.24.0-win.20261205`;
  rounds 28-29 (`9425b5f8a`, `68013e775`) validate the policy enforcement fixes in section 2a.

## 1a. Measured merge cost (2026-12-05)

A trial merge of upstream `main` (`e98e085b9`, 439 commits after `v0.24.0`) into the fork head
(`0bf414f92`), not committed:

| Measure | Result |
| --- | --- |
| Conflicted files | 8: 6 version or lock metadata (`pyproject.toml` x4, `uv.lock`, `version.py`), `tests/e2e_ui/chat/test_native_claude_login_slash_dead_end.py`, `web/src/hooks/SessionUpdatesProvider.tsx` |
| Patch fingerprints | 155 patches: 113 unchanged, 3 changed (`claude_native.bridge._wait_for_claude_prompt_ready`, `codex_native.bridge.codex_mcp_config_overrides`, `routes.hosts.create_hosts_router`), the rest unguarded by design (constants, stdlib) |

The isolation goal holds: a 439-commit upstream update needs two real conflict resolutions and three
wrapper reviews. Upstream files the fork modifies: 205 (unchanged by the 2026-12-05 fixes, which all
went into fork leaf modules).

## 2a. Done 2026-12-05: policy enforcement on Windows

A live policy check (new `policies` group in the live-check script) found that session and server
policies were only partly enforced for native agents on Windows. Fixed and verified live on the dev
stack (8 of 8 cases pass for Claude and Codex; before: 5 failed):

- Shell policies now understand Windows (W-144): Claude's `PowerShell` tool, cmd and PowerShell
  verbs, `cmd /c` / `powershell -c` / `-EncodedCommand` wrappers, `git.exe`, and Codex `apply_patch`.
  Fork wrappers on seven built-in handlers; upstream policy files unchanged; 121 tests.
- Codex policy hooks start on installed hosts (W-145): the hook line was cmd-quoted and Codex runs
  hooks in PowerShell, so with the MSI's `Omnigent CLI` path no Codex tool call was policy-checked.
- An unanswered policy ASK no longer times out into an allow (W-146, every platform; upstream
  security report pending the maintainer's choice of disclosure).
- 34 upstream test files that crashed pytest on Windows (signal timeouts) now run (W-147).
- Installer: upgrades rewrote ~7,000 `.pyc` files because bytecode embedded the build folder; the
  packaging script now builds deterministic bytecode and drops Tcl/Tk and pythonwin (~1,500 files).
- Merge cost: 11 platform markers moved out of upstream test files; `chatStore.ts` seams 13 to 9.

| Measure (v0.24.0..HEAD) | Value |
| --- | --- |
| Files differing from upstream | 544 (+55.9k / -1.4k lines) |
| Fork-owned files added | 340 |
| Upstream files modified | 204: 67 production (omnigent, web, electron, deploy), 120 tests, rest docs/CI |
| Patch registrations | 96 |
| Fork leaf modules | 77 |
| Platform markers (`posix_only` and friends) | 183 |
| OPEN-WORK rows | 137 (64 open, 48 done or closed, the rest deferred, superseded or human acceptance) |

The remaining merge cost is concentrated in upstream test files (POSIX-only guards edited inline),
`web/src/stores/chatStore.ts` (about 20 one-line readiness calls), and a handful of in-body hunks in
`claude_native/bridge.py`, `codex_executor.py`, `spec/parser.py`/`validator.py` and
`runner/native/orchestration.py`.

## 2. Done today

Release `0.24.0-win.20261204.2` (MSI, branded `setup.exe` that installs psmux 3.4, update folder) and
server image `0.24.0-win.20261204.3`:

- Copilot: `copilot login` before the `gh` token (fixes HTTP 403), refused credentials explained in
  the picker, failed model listings backed off for 60 s, Copilot listed under Harnesses with `auto`.
- `omni prerequisites` (`--fix`) for psmux 3.4+, winget and the harness CLIs.
- Terminals: plain psmux reads (readiness detected; no 180 s warnings), no 2-3 s probe on first
  attach.
- Claude hook lifecycle evidence recorded on Windows; WinError 10054 teardown noise demoted.
- Server image pinned to `uv.lock`; CI now starts the server and waits for `/health`. The previous
  unpinned image picked up opentelemetry-api 1.46.0 and failed every request; it was withdrawn.

Review (88-agent swarm, 65 findings confirmed, 12 refuted) and fixes, as separate commits:

- Security: `omni prerequisites` and the workspace content search never run executables from the
  current directory; Codex MCP login sharing writes its record atomically before the key copy and
  prunes only Codex-shaped accounts; Copilot refusal text is capped and token-redacted.
- Correctness: `omni claude`/`codex`/`antigravity` refuse local console attach on Windows before a
  session exists (they crashed); Codex bridge dirs that exiting processes still held are removed
  with retries (they leaked with their MCP key copies); naive login timestamps normalised; psmux
  launch timeout, private-dir cleanup and PATH-only resolution.
- Isolation: runner spawn arguments are upstream on POSIX again (W-100); `inject_user_message` and
  `runner/routing.py` are byte-identical to upstream again (W-020); the dead capture bridge and
  test-only helpers are gone.
- Docs: README, QUICKSTART, SUPPORT-LIMITS and UPSTREAM brought up to v0.24 behaviour.

## 3. Open items worth doing next

| Item | Why | Effort |
| --- | --- | --- |
| Faster MSI updates: build the next release with `afterInstallExecute` (stable component IDs since .2); ship the private Python stdlib as a zip to cut thousands of files | updates rewrite ~18,300 files today | S / M |
| W-133 host-advertised ACP picker agents are global | needs a product decision (seed only known slugs, or scope to the host owner) | S |
| W-134 stale `copilot login` wins over a working `gh` token | retry once with `gh` when a token-less start fails | S |
| W-132 Claude debug-log capture uses POSIX file APIs | only when debug capture is enabled | S |
| W-067 Windows local console attach client | `omni claude`/`codex` locally (refused today; web terminal works) | L |
| Move inline POSIX guards out of upstream test files | largest recurring merge cost | M |
| `chatStore.ts` readiness calls behind one seam | second largest web conflict risk | M |
| W-082/W-021 tmux-literal sites and a terminal backend seam | prerequisite for upstreaming the psmux backend | L |

## 4. Upstream PR plan

Open now (filed earlier, waiting for maintainers): #15649 command-text helper (one runner-cancelled
job to re-run) and #15755 disabled-servers `FileLock` (closes #15754).

Opened as drafts on 2026-12-04 (committed and pushed with upstream's own hooks from a Linux
environment), each with its issue:

| PR | Issue | Change | Removes from the fork |
| --- | --- | --- | --- |
| #16047 | #16040 | count `copilot login` as ready and in `omnigent setup`; Copilot CLI credential order; login hint | `copilot_cli_login.py`, 3 patches |
| #16043 | #16042 | account model list for the `copilot` harness in the launch picker | `copilot_models.py`, 1 patch |
| #16045 | #16044 | re-probe an empty model catalog after 60 s | `windows_catalog_store.py`, 1 patch |
| #16049 | #16048 | lifecycle evidence reads without `O_NOFOLLOW` | `windows_lifecycle.py`, 1 patch |

Opened as drafts on 2026-12-05 (public disclosure chosen by the maintainer), policy bugs that also
affect Linux and macOS:

| PR | Issue | Change |
| --- | --- | --- |
| #16130 | #16127 | Claude native evaluate-policy hooks get a 86400 s timeout, so an unanswered ASK no longer times out into an allow after 600 s |
| #16131 | #16128 | `blast_radius` reuses the shared shell parser: `&`, `(...)`, `bash -c`, `env`, `FOO=1`, `/bin/rm`, `sudo`, `nohup` |
| #16132 | #16129 | `github_policy` normalises path-qualified `git`/`gh` heads like `gitlab_policy` |

Dropped as duplicates: the attach close-code fix (upstream #8930 and #8958 already address #8929).

Series toward a complete Windows integration PR, in order (each step shrinks the fork and builds
reviewer trust):

1. Small universal fixes (above, plus the Docker image pinned to `uv.lock` with a `/health` smoke,
   which upstream images also need: an unpinned build today gets the broken opentelemetry pair).
2. Copilot features (login, model list, then picker grouping via an extension point).
3. Platform seams upstream would own: platform-neutral file-safety helpers (no `O_NOFOLLOW`
   assumption), exclusive loopback binds, a process-tree spawn/terminate helper, and `posix_only`
   markers applied upstream (the marker already exists; about 180 additions, best with a Windows
   CI job).
4. A pluggable terminal multiplexer backend (RFC first), tmux and psmux implementations.
5. The Windows backend by layer (process tree, daemon, sockets, auth tokens, native harness glue),
   after real-use soak on this fork.
6. A Windows CI job, then packaging (MSI/bundle) as a separate, optional contribution.

## 5. Decisions for the maintainer

1. Mark the four draft PRs ready for review when you want maintainers to look at them.
2. W-133: scope of host-advertised ACP agents.
3. When to start the RFC for the terminal backend seam (step 4), which gates the large PRs.
