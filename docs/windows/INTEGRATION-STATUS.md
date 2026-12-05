# Windows integration status (2026-12-05)

Status of the Windows fork on `windows-parity/v0.24-integration` against upstream `v0.24.0`.
Audience: the fork maintainer deciding what to fix next and what to propose upstream. Details live
in [OPEN-WORK.md](OPEN-WORK.md) (W-numbers) and [HANDOVER-CURRENT.md](HANDOVER-CURRENT.md) (CI rounds).

## 1. Summary

- **Native Windows works end to end.** Claude Code, Codex and Copilot (SDK and ACP) run in
  psmux-backed terminals with tmux control-mode attach, MCP tools, approvals and session policies,
  file browsing and diffs, resume after restart, and an MSI or `setup.exe` install with self-update.
- **The isolation goal holds.** Windows behaviour lives in fork-owned leaf modules attached through
  the patch registry; fingerprints fail loudly when upstream changes a wrapped function. A trial merge
  of 439 upstream commits needs 2 real conflict resolutions and 3 wrapper reviews (section 2).
- **Hardened on 2026-12-05.** A live policy check, stress tests and three Windows audits found and
  fixed policy-enforcement gaps (security), Swedish-text corruption (UTF-8 / Windows-1252 / OEM 850),
  path and shell assumptions, and leaks (section 3).
- **Upstream.** Nine draft PRs are filed (section 5), including three policy fixes that also
  affect Linux and macOS.
- **CI:** 32 of 50 rounds used. Releases: `0.24.0-win.20261205.3` (all section 3 fixes, round 32
  on `45bf7d8f5`) is built; `.2` is deployed until it is installed. W-156 (runner PATH refresh) and
  W-157 (owner claims with creation times) landed after `.3` and need a CI round.

## 2. Isolation and merge cost

| Measure (v0.24.0..HEAD) | Value |
| --- | --- |
| Files differing from upstream | 587 (+62.7k / -1.4k lines) |
| Fork-owned files added | 382 |
| Upstream files modified | 205: 78 production, 120 tests, 7 docs/CI |
| Patches (registry, incl. loops) | 165 |
| Platform markers in the fork test plugin | 243 |
| OPEN-WORK rows | 155 (71 open) |

Trial merge of upstream `main` (`e98e085b9`, 439 commits after `v0.24.0`) into `0bf414f92`, not
committed:

| Measure | Result |
| --- | --- |
| Conflicted files | 8: 6 version/lock metadata, `tests/e2e_ui/chat/test_native_claude_login_slash_dead_end.py`, `web/src/hooks/SessionUpdatesProvider.tsx` |
| Patch fingerprints | 113 unchanged, 3 changed (`claude_native.bridge._wait_for_claude_prompt_ready`, `codex_native.bridge.codex_mcp_config_overrides`, `routes.hosts.create_hosts_router`), the rest unguarded by design |

All 2026-12-05 fixes went into fork leaf modules; one upstream file gained three appended lines
(`inner/os_env.py`: `apply_main`, because its helper runs as `python -m`). Remaining merge risk sits in
upstream test files (inline Windows edits), `web/src/stores/chatStore.ts` (9 seam hunks, from 13) and
a few in-body hunks in `claude_native/bridge.py`, `codex_executor.py`, `spec/parser.py` and
`runner/native/orchestration.py`.

## 3. Done on 2026-12-05

Security and policies (live-checked on the dev stack: 8 of 8 policy cases for Claude and Codex, 5
failed before):
- Shell policies understand Windows: Claude's `PowerShell` tool, PowerShell/cmd verbs, `cmd /c`,
  `powershell -c`, `-EncodedCommand`, `git.exe`, `&`, `env`/`sudo`/`nohup`, and Codex `apply_patch`
  (`blast_radius`, `github_policy`, `gitlab_policy`, `block_working_dir_changes`, `ask_on_os_tools`,
  `read_only_os`, `worktree_guard`); `cel_policy` and `risk_score_policy` rules for Bash also judge
  PowerShell and Codex shell calls (W-144, W-148).
- Codex policy hooks start on installed hosts; they never did with the MSI's `Omnigent CLI` path
  (W-145).
- An unanswered policy ASK no longer times out into an allow after 600 s, on every platform (W-146).
- A Claude policy hook that cannot be converted for Windows refuses the launch instead of running
  ungated.

Swedish text and encodings (UTF-8, Windows-1252, console code page 850):
- The agent's file tools keep a file's encoding, BOM and line endings (an edit destroyed every å/ä/ö
  in Windows-1252 files and turned LF into CRLF).
- Shell output from cmd and PowerShell 5 decodes correctly; the file viewer and diffs show
  Windows-1252 files as text; CLI processes run in UTF-8 mode; the `.cmd` launcher works with Swedish
  paths.

Windows behaviour and reliability:
- Workspaces over 258 characters are refused at create (they failed later with WinError 267).
- "New shell" offers PowerShell/cmd/Git Bash instead of the WSL `bash.exe`.
- MCP server enable/disable works; token refresh is locked across processes; API-key and cookie
  secret files are owner-only.
- ACP logs no longer land in NTFS alternate data streams; MCP relays use the real temp folder;
  orphaned psmux `__warm__` spares are reaped; Copilot reports "not installed" without its SDK.
- Tests: `/tmp` in the upstream test conftest no longer litters drive roots; 34 upstream test files
  that crashed pytest on Windows run; about 40 POSIX-only tests are scoped in the fork plugin.

Releases: `0.24.0-win.20261205` and `.2` (clients and server images), with deterministic bytecode
(upgrades skip unchanged files) and 1,500 fewer installed files.

## 4. Open items worth doing next

| Item | Why | Effort |
| --- | --- | --- |
| W-150 intermittent "panel is covering Claude Code's input box" on a slower host | diagnostics now log the covering screen; fix once it is identified | S-M |
| W-152 a message to an archived session relaunches a runner nothing stops | upstream, all platforms; fix is one `_spawn_archive_stop` call after the relaunch | S (upstream) |
| W-154 encoding follow-ups | SDK attachment decodes, cp850 files in the viewer (rare) | S |
| W-133 host-advertised ACP picker agents are global | product decision | S |
| W-067 Windows local console attach | `omni claude`/`codex` locally (web terminal works) | L |
| W-082/W-021 terminal backend seam | prerequisite for upstreaming the psmux backend | L |
| W-155 upstream validation gaps | whitespace-only messages dropped, policy limit 0/negative accepted | S (upstream) |

## 5. Upstream PRs

Open, waiting for maintainers: #15649 command-text helper, #15755 disabled-servers `FileLock`
(closes #15754).

Drafts filed 2026-12-04:

| PR | Issue | Change | Removes from the fork |
| --- | --- | --- | --- |
| #16047 | #16040 | `copilot login` counts as ready; Copilot CLI credential order; login hint | `copilot_cli_login.py`, 3 patches |
| #16043 | #16042 | account model list for the `copilot` harness | `copilot_models.py`, 1 patch |
| #16045 | #16044 | re-probe an empty model catalog after 60 s | `windows_catalog_store.py`, 1 patch |
| #16049 | #16048 | lifecycle evidence reads without `O_NOFOLLOW` | `windows_lifecycle.py`, 1 patch |

Drafts filed 2026-12-05 (public disclosure chosen by the maintainer; Linux and macOS are affected
too):

| PR | Issue | Change |
| --- | --- | --- |
| #16130 | #16127 | Claude evaluate-policy hooks get a 86400 s timeout, so an unanswered ASK does not become an allow |
| #16131 | #16128 | `blast_radius` uses the shared shell parser (`&`, `(...)`, `bash -c`, `env`, `/bin/rm`, `sudo`, `nohup`) |
| #16132 | #16129 | `github_policy` normalises path-qualified `git`/`gh` heads |

Next candidates: the Docker image pinned to `uv.lock` with a `/health` smoke; ACP log names without
`:`; the W-155 validation gaps as issues.

Series toward a complete Windows integration PR (each step shrinks the fork): small universal fixes
→ Copilot features → platform seams upstream would own (file-safety helpers without `O_NOFOLLOW`,
exclusive loopback binds, a process-tree helper, `posix_only` markers with a Windows CI job) → a
pluggable terminal backend (RFC first; tmux and psmux) → the Windows backend by layer after real-use
soak → packaging as an optional contribution.

## 6. Decisions for the maintainer

1. Mark the nine draft PRs ready for review when you want maintainers to see them.
2. W-133: scope of host-advertised ACP agents.
3. When to start the terminal-backend RFC, which gates the large PRs.
4. Merge upstream `main` regularly while the cost stays this low (2 conflicts and 3 wrapper reviews
   for 439 commits).
