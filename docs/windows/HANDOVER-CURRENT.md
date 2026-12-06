# Current handover: Windows fork, v0.24 integration (2026-12-06, release candidate `.2` deployed)

**Start with [STABLE-RELEASE-PLAN.md](STABLE-RELEASE-PLAN.md)** (state, verified goals, what is left, prioritised backlog) and [DEV-LOOP.md](DEV-LOOP.md). The sections below are the longer-running working notes.

Opening prompt for the next session. The v0.23 handovers are archived in
[archive/HANDOVER-v0.23-ISOLATION-2026-12-02.md](archive/HANDOVER-v0.23-ISOLATION-2026-12-02.md)
and [archive/HANDOVER-v0.23-INTEGRATION-2026-12-01.md](archive/HANDOVER-v0.23-INTEGRATION-2026-12-01.md).

## How to work in this session (read first)

The previous session stopped several times with work unfinished and asked for permission
it already had. Do not do that.

- **Keep going until a stop condition is met.** Work through "Next steps" in order without
  pausing for confirmation. Everything in those steps is already authorized (see
  "Permissions").
- **Stop conditions, the only ones:** (a) the definition of done below is met; (b) the round
  budget is used up; (c) the next action needs a permission listed as "not allowed"; (d) a
  real product decision with more than one defensible answer (state the options and your
  recommendation). Failing tests, hangs and unclear causes are not stop conditions;
  diagnose them.
- **Never end a turn on "Should I continue?"** for authorized work. If you must end a turn,
  say exactly what is still running (process, run ID) and what you will do when it
  finishes.
- **Long local runs:** start them in the background with output to a log file under the
  evidence folder, and use the time for other steps. Never wait without a timeout, and
  always know the PID you started.
- **Record as you go:** update the round table in
  [RELEASE-INTEGRATION-0.24.md](RELEASE-INTEGRATION-0.24.md) and this file before each push,
  so a context reset loses nothing.

First actions:
1. Read `AGENTS.md`, then `.claude/skills/omnigent-release-integration/SKILL.md` and
   `references/windows-lessons.md`.
2. Verify state: `git branch --show-current` is `windows-parity/v0.24-integration`,
   `git rev-parse --short HEAD` is `30355efb2` or later, and `git status --short`.
3. Continue at "Next steps" step 1.

## Definition of done for v0.24

1. One SHA on `windows-parity/v0.24-integration` with green Fork release validation and
   Lint, then green Integration, E2E, E2E UI and Docker (`publish=false`) on that same SHA (v0.23 ran all six; v0.24 round 8 missed E2E UI, run in round 11).
2. The release record shows that final-SHA validation with run IDs, and this handover is
   updated for human acceptance.
3. Human acceptance steps (W-008, W-009) are written out for the maintainer; the maintainer
   performs them.

## State

| Item | Value |
| --- | --- |
| Branch | `windows-parity/v0.24-integration`; validated SHA `e87c4a4d6` (round 13, all six workflows); later commits are documentation and a psmux test timing window (round 14) |
| Last pushed | round 14 (documentation and one test timing change; Fork and Lint) |
| Merge commit | `c7d89f736` (parents `5a14531b2`, the v0.23 branch tip, and `0814a5599`, upstream v0.24.0) |
| Upstream refs | `refs/upstream-release/v0.24.0` = `0814a5599d516862ab6e1bfd5e5c09a31f76c559`; v0.23.0 = `033963227a3b54803ae00c5ef0f0f6fe97f5549d` |
| Remotes | `origin` (the fork) only; upstream tags live in `refs/upstream-release/*` |
| Earlier checkpoint | `windows-parity/v0.23-integration` at `5a14531b2` (validated v0.23) |
| Worktrees | `..\_evidence\upstream-pr-20261202\wt` (`fix/command-text-helper`) and `..\_evidence\upstream-pr-20261203\wt` (`fix/disabled-servers-filelock`); both pushed, keep until the upstream PRs need no local changes. The temporary v0.23 baseline worktree was removed after round 6 |
| Branches | Deleted on 2026-12-03 at the maintainer's request, without backup tags: `windows-parity/v0.20-integration` (`a67684ae0`), `v0.20-isolation-p3-p5` (`06b3c4e2d`), `v0.19-isolation-p1-p2` (`430ea3caa`) and `v0.14-isolation` (`ca0088b9c`). Kept: v0.24 (current), v0.23 (until v0.24 acceptance), the policy-protected v0.14, v0.17 and v0.19 integration branches, and the two `fix/*` branches behind open upstream PRs |

Records: [RELEASE-INTEGRATION-0.24.md](RELEASE-INTEGRATION-0.24.md) (merge, rounds, audits),
[OPEN-WORK.md](OPEN-WORK.md) (W-IDs), [SUPPORT-LIMITS.md](SUPPORT-LIMITS.md),
[UPSTREAM.md](UPSTREAM.md).

## CI rounds and budget

Budget: 50 rounds (32 used by 2026-12-05) (10 set 2026-12-02, raised to 15 and then 20 on 2026-12-03, and to 25, 30 and 50 on 2026-12-04).
A round is one push plus its manual dispatches. **17 used, 8 left** (counting round 17).

| Round | SHA | Runs | Result |
| --- | --- | --- | --- |
| 1 | `c7d89f736` | fork 46977386921, lint 46977394995 | two fork contract tests failed; fixed `c0e65ab61` |
| 2 | `c0e65ab61` | fork 46980322603, lint 46980328843 | content-search transport test (moved `_SEARCH_SCRIPT`); fixed `c843c2585` |
| 3 | `c843c2585` | fork 47076790760, lint 47076796464 | new POSIX-only v0.24 test (W-055); marked `posix_only` |
| 4 | `c186d77bf` | fork 47084840629, lint 47084845742 | psmux pane-output read race; fixed `8b9f90674` |
| 5 | `5685ac811` | fork 47088181528, lint 47088188350 | Lint green; "Broader Windows unit sweep" died with no summary (cause and fix in step 1) |
| 6 | `dcd03a78e` | fork 47113690411, lint 47113697222 | Lint and Linux green; Windows job hit its 35-minute limit; 94 v0.24 test failures in the JUnit |
| 7 | `a1213aa02` | fork 47123470128, lint 47123476153 | all green; sweep 6,633 tests, 0 failures |
| 8 | `327f8ae35` | fork 47131734656, lint 47131741520, integration 47131750029, e2e 47131757189, docker 47131762881 | validated; one accepted pre-existing upstream E2E failure |
| 9 | documentation | no dispatch | final-SHA records, acceptance steps, open items W-100 to W-103 |
| 10 | `2930a4665` | fork 47147664570, lint 47147670682 | update client, identifier scrub; green |
| 11 | `54007f011` | fork 47156341564, lint 47156349126, docker 47156357159, integration 47157839665, e2e 47157848958, e2e-ui 47161919311 | release source; all green except W-103 (E2E) and four E2E UI tests that fail identically upstream (47072746422) |
| 12 | `82e03ec72` | fork 47173826523, lint 47173833104, integration 47173839795, e2e 47173847134, e2e-ui 47173855432, docker 47173863533 | security fixes (Job Object refusal, psmux pane env, owner-only login tokens); green except W-103 (E2E) and four E2E UI tests that fail identically upstream; `test_login_slash_is_not_silently_spent_on_the_model` flaked (fixed in round 13) |
| 13 | `e87c4a4d6` | fork 47186051699, lint 47186057711, integration 47186064372, e2e 47186072180, e2e-ui 47186079906, docker 47186087314 | **validated release SHA**: Developer Mode independence (W-111), Codex credential sync, psmux orphan sweep, folder picker drives, upstream Pi test fix (W-103 closed), login test flake; green except four upstream-baseline E2E UI tests |
| 14 | see release record | fork, lint | documentation and the psmux pane poll window |
| 15 | `c1dfe7799` | fork 47312810008, lint 47312850709 | Codex login copy from a previous account replaced; green |
| 16 | `8500cd9ed` | fork 47331463178, lint 47331468122 | control-mode terminals, encrypted Codex MCP logins, 8.3 temp paths, dead psmux server, empty catalog; fork green, lint failed (pyrefly: Windows-only import on Linux) |
| 17 | `6ad844582` | fork 47343669243, lint 47343675067 | lint fix, Copilot picker agents and CLI login; superseded by round 18 |
| 18 | `19ba14f3d` | fork 47355129927, lint 47355136605, integration 47355142930, e2e 47355148791, e2e-ui 47355155819, docker 47355161918 | **release 0.24.0-win.20261204**: Copilot model list; green except the four upstream-baseline E2E UI tests |
| 19 | `da0a4591c` | fork 47373182078, lint 47373190504, integration 47373196692, e2e 47373204707, e2e-ui 47373212487, docker 47373219277 | `omni prerequisites` (W-126), psmux version warning, Copilot under Harnesses, `auto` default model; green except the four upstream-baseline E2E UI tests |
| 20 | `abfedae41` | fork 47382576353, lint 47382582348, integration 47382589207, e2e 47382595372, e2e-ui 47382601964, docker 47382608342 | Copilot credential order (W-127), runner log fixes W-128 to W-131; fork failed: the terminal contract test still expected the styled psmux read W-128 removed (test moved to the plain contract, round 21) |
| 21 | `a692f2b69` | fork 47385765580, lint 47385771199, integration 47385776854, e2e 47385782158, e2e-ui 47385788743, docker 47385794205 | contract test moved to the plain psmux read; superseded by round 22 (review fixes) |
| 22 | `19397ef4c` | fork 47390635820, lint 47390642894, integration 47390649373, e2e 47390655926, e2e-ui 47390661666, docker 47390667517 | **release 0.24.0-win.20261204.2** clients; green except upstream-baseline E2E UI tests. Its server image was withdrawn (unpinned install got opentelemetry-api 1.46.0; every request failed) |
| 23 | `d45301b62` | fork 47401106911, lint 47401112573, integration 47401120115, e2e 47401126034, e2e-ui 47401134686, docker 47401141910 | review fix batch (W-137); fork failed: PATH-only psmux lookup raised without psmux on the runner (fixed `687e41e05`); one Pi E2E flake |
| 24 | `687e41e05` | fork 47405002058, lint 47405008117, integration 47405013162, e2e 47405018328, e2e-ui 47405023282, docker 47405028088 | psmux fallback; server image pinned to uv.lock with a /health smoke (`2cc6b0879`, image 0.24.0-win.20261204.3 deployed) |
| 25 | `1de04ed99` | fork 47420124689, lint 47420131508, integration 47420136889, e2e 47420142946, e2e-ui 47420148603 (cancelled), docker 47420155036 | Copilot/ACP picker model choice, test-run cleanup; fork failed only the `console-attach` gate test (expected the old pass) and a Pi gateway timing flake |
| 26 | `c2c85d09b` | fork 47423711570, lint 47423717474, integration 47423722814, e2e 47423727769, e2e-ui 47423733173, docker 47423739098 | **release 0.24.0-win.20261205** clients; green except the four upstream-baseline E2E UI tests (two `test_claude_model_picker`, two `test_native_codex_side_chat`); the Pi flake did not repeat |
| 27 | `fdbf300bf` | fork 47506659747, lint 47506662521 | W-134 stale Copilot login retries with the gh token; green |
| 28 | `9425b5f8a` | fork 47513340029, lint 47513342968, integration 47513345914, e2e 47513348776, e2e-ui 47513351462, docker 47513354288 | Windows policy enforcement (W-144 to W-147), review fixes, marker move, chatStore seams; all green except the four upstream-baseline E2E UI tests and the fork marker audit (expected markers moved to the plugin) |
| 29 | `68013e775` | fork 47516949814, lint 47516952379 | marker audit accepts plugin-owned markers; test/docs/CI-only on top of round 28 |
| 30 | `650f73554` | fork 47525219349, lint 47525221997, integration 47525224562, e2e 47525227250, e2e-ui 47525229591, docker 47525232062 | W-148 hook fail-closed, Copilot SDK readiness, test-conftest /tmp; green except the four upstream-baseline E2E UI tests and Fork (panel diagnostics captured the pane once more on launcher dialogs; fixed in `3a9b43d7f`, Fork 47529948545 green) |
| 31 | `5b7673407` | fork 47536058625, lint 47536061251, integration 47536064494, e2e 47536067469, e2e-ui 47536070664, docker 47536073342 | path, encoding (Swedish), shell and lock fixes from the 2026-12-05 audits; Fork failed 7 tests in the broader Windows sweep (the `_platform` shell patch imported `omnigent.terminals`, so `python -S` sandbox launchers crashed on `httpx`; the cp1252 read broke two upstream `_read_impl` contracts; the Databricks token wrapper changed upstream's command text); E2E UI only the four upstream-baseline tests; fixed in `45bf7d8f5` |
| 32 | `45bf7d8f5` | fork 47541468292, lint 47541472012, integration 47541475801, e2e 47541478882, e2e-ui 47541481708, docker 47541484771 | **release 0.24.0-win.20261205.3**: green except the four upstream-baseline E2E UI tests (`test_claude_model_picker` x2, `test_native_codex_side_chat` desktop and mobile) |

## Next steps (in order)

### 1. Rounds 5 and 6 (done)

- Round 5: v0.24's Claude SDK `close()` force-closes a live CLI, and the fork's Windows
  `terminate_tree` sent CTRL_BREAK to a PID that leads no console group, which breaks every
  process on the console (`0xC000013A`). Fixed in `fd533e5f8` ("Fix after round 5").
- Round 6: the sweep no longer crashed, but the 35-minute job limit cut it off, and the
  interrupted JUnit showed 94 failing cases in tests new or changed in v0.24. Round 7 raises the
  limit to 50 minutes, fixes the Pi plugin symlink refusal on Windows, and scopes 93 cases to POSIX
  through the marker registry with reasons ("Fix after round 6"). Evidence:
  `..\_evidence\v024-integration-20261202\sweep\` (`ci-r6-artifact\`, `devmode\`, `r7-local\`,
  `triage-r6.md`, `triage-posix-r6.md`).
- Local runs need Developer Mode (enabled 2026-12-03) so tests can create symlinks; the 11 tracked
  symlinks in the checkout were re-created with `git checkout-index --force`.

### 2. Rounds 7 and 8 (done)

- Round 7 (`a1213aa02`): Fork release validation and Lint all green.
- Round 8 (`327f8ae35`, the validated SHA): Fork, Lint, Integration and Docker (`publish=false`)
  green; E2E green except one pre-existing upstream nightly failure, accepted by the maintainer on
  2026-12-03 (release record, Validation evidence; watched as W-103).

### 3. Final-SHA validation (done)

Round 13 on `e87c4a4d6`: Fork release validation (green on attempt 2 after a psmux timing flake),
Lint, Integration, E2E and Docker green; E2E UI green except four tests that fail identically on
upstream main (two Claude model-picker, two Codex side-chat). W-103 is closed by the cherry-picked
upstream fix `86168e8eb`. Run IDs in [RELEASE-INTEGRATION-0.24.md](RELEASE-INTEGRATION-0.24.md).

### 4. Human acceptance (maintainer; W-008, W-009)

Artifacts of the validated SHA `e87c4a4d651139775f315fec3b13175d2fbbfc1d` (kept until 2027-01-02):
[CLI bundle](https://github.com/MusicPartner/omnigent/actions/runs/47186051699/artifacts/15770877018)
and [desktop ZIP](https://github.com/MusicPartner/omnigent/actions/runs/47186051699/artifacts/15770597968).
The maintainer's per-user installer for this SHA is built outside the repository from these artifacts.
Use an isolated state or back up `%USERPROFILE%\.omnigent` first; do not downgrade against a
migrated database without restoring the backup.

1. Identity (W-009): extract the CLI bundle to a new folder; `BUNDLE-PROVENANCE.json` shows
   `source_sha` `e87c4a4d6511…` and `expected_version` `0.24.0`. Run `INSTALL.cmd`, open a new
   PowerShell, then `where.exe omni`, `omni --version` (0.24.0) and `(Get-Command omni).Source`.
   Start the server and note the printed UI URL; record executable, command, version and URL.
2. Workspaces: a folder on another drive with a space and non-ASCII characters; check
   breadcrumbs and worktrees.
3. Fresh Claude, Codex and Copilot sessions with economical models: trust prompt and startup,
   rendering, cursor, Escape and window resize.
4. Two panes: short, multiline and a 20 KB paste; resume a chat.
5. Native PowerShell `Start-Sleep -Seconds 30`, Stop Session, then send another message without
   opening the terminal.
6. A file edit shows the original content; hooks fire.
7. Desktop: unzip the desktop artifact and start `Omnigent Dev.exe` while an independent `omni`
   runs in a terminal. Quit the desktop app: only its own work exits and the independent CLI
   survives.
8. Small image and ZIP reads, Stop and resume in the vendor sandbox.
9. Optional: build the MSI with the maintainer's local release skill (steps 1 to 3 and 5, no
   publishing) and check install, the CLI/Desktop feature choice, Change and uninstall.

Record pass, fail or not performed for each item in the release record's "Human acceptance".
Rollback: `UNINSTALL.cmd` from the bundle, delete the desktop folder, restore the backup.

### 5. After acceptance, before the v0.25 merge: reduce the footprint (W-101, W-100)

Approved by the maintainer on 2026-12-03. Follow OPEN-WORK W-101: mechanical marker and plugin
moves and verified reverts first, then sibling test files, then product code to registry
wrappers and leaf calls. Fix W-100 (Windows-only spawn arguments) in the same batch. Use
low-cost sub-agents for the mechanical moves and verify every diff. Upstream PRs need the
maintainer's approval for each one. Record the footprint numbers before and after.

### 6. Self-hosted updates (W-102, approved 2026-12-03)

Design approved by the maintainer: the MSI is the single update unit for the CLI and the
desktop app; each fork build gets its own version; files are served as a static folder from
the maintainer's internal host; the maintainer uploads releases manually. Deployment details
(host names, registry, release skill, PRD) are kept outside this public repository, in the
maintainer's local `_scripts` folder and user-level skills. Implement as its own batch with a CI
round, after the validated SHA.

Status 2026-12-03: client implemented and tested locally (W-102); the maintainer's local
`_scripts\package-omnigent.ps1` builds the MSI with `-Release`, `-UpdateBaseUrl` and
`-StageUpdateFolder`. Next: CI round for the batch, then the first upload.

### 7. Fork features beyond Windows (same maintenance policy)

Some fork changes are not Windows-specific; they fill upstream gaps the maintainer asked for.
They follow the Windows policy exactly: upstream lines stay byte-identical, the code lives in
fork-owned leaf modules hooked in through the patch registry (a fingerprint mismatch fails the
next integration loudly), and each is an upstream candidate in OPEN-WORK. At every version
integration, check each row: if upstream now covers it, delete the leaf module and its patches
instead of re-adapting them.

| Feature | Leaf module | Patch points | Delete when upstream |
| --- | --- | --- | --- |
| Empty model catalog re-checked after 60 s (W-116) | `omnigent/models/windows_catalog_store.py` | `model_catalog_store.catalog_is_stale` | stops caching a transient empty picker for the full TTL |
| Copilot account login via `copilot login`; Copilot CLI credential order (W-121, W-127) | `omnigent/onboarding/copilot_cli_login.py` | `harness_readiness._harness_availability`, `copilot_executor.CopilotExecutor._ensure_session`, `copilot_executor._ambient_github_token` | counts a Copilot CLI login as a Copilot credential and prefers it to the `gh` token |
| Copilot picker agent; host-advertised ACP agents in the picker (W-122) | `omnigent/server/fork_picker_agents.py`, `web/src/lib/pickerSdkHarnesses.ts` | `server.app._ensure_default_acp_agents`, `server.routes.host_tunnel.create_host_tunnel_router`; web: one condition in `agentGrouping.partitionPickerEntries` (lists Copilot under Harnesses) | seeds an SDK Copilot agent and surfaces `acp:<slug>` agents a host advertises |
| Copilot model list in the picker (W-123) | `omnigent/inner/copilot_models.py` | `host.connect.HostProcess._handle_model_options` | serves model options for the `copilot` harness |
| Runner relaunched for an archived session is stopped (W-152) | `omnigent/server/fork_archived_runner_stop.py` | `server.routes.sessions._launch_runner_on_host` | schedules the archive teardown after a launch for an archived session (or refuses messages to archived sessions) |
| Specs with `allow_network: false` are refused unless the sandbox enforces it (fail-closed) | `omnigent/inner/sandbox_capabilities.py` | `spec/parser.py`, `spec/validator.py` (`sandbox_network_deny_error`) | upstream refuses an unenforceable network deny itself |
| Windows shell commands judged by the shell policies (blast_radius, worktree, read-only, working dir, git hosts, CEL, risk score) on every server, since the server is Linux | `omnigent/policies/windows_shell.py`, `windows_wrappers.py` | `omnigent.policies.builtins.*` evaluators | upstream policies parse PowerShell and cmd |
| Encoding-preserving file tools (UTF-8/cp1252, BOM, line endings) and console-aware command output | `omnigent/inner/windows_os_text.py` | `os_env._read_impl`/`_write_impl`/`_edit_impl`/`_is_binary_file`, `_proc.run_isolated` | upstream keeps a file's encoding and line endings |
| Codex app-server close failure is logged, not raised, outside the strict Windows Stop | `omnigent/runner/native/orchestration.py` (mid-body, with `windows_interrupt.STRICT_CODEX_TEARDOWN`) | `teardown_codex_native_app_server` | upstream closes after a cancelled forwarder wait |
| Worktree paths use native separators; removal waits for exiting runners (W-168) | `omnigent/windows_path_fixes.py`, `omnigent/host/windows_worktree_release.py` | `git_worktree._main_work_tree`, `list_worktrees`, `remove_worktree` | upstream returns git's `C:/` spelling and removes immediately |
| Shared-worktree check bounded by real sharers on Windows paths (W-169) | `omnigent/stores/windows_workspace_sharers.py` | `SqlAlchemyConversationStore.has_other_live_session_in_workspace` | upstream bounds by every session on the host |
| Runner drains after its primary session is deleted (W-170) | `omnigent/runner/fork_primary_session_exit.py` | `runner.transports.ws_tunnel.serve.serve_tunnel` (wraps the ASGI app; `_entry` itself is `__main__` and unpatchable) | upstream idles until the idle timeout |

#### Upstream proposals that would shrink the fork (review of 2026-12-04)

Ranked by fork code removed per upstream change; none needs a product decision except 4 and 5.
Propose only when the maintainer asks.

1. Copilot: count `copilot login` as ready, prefer it to the `gh` token (the Copilot CLI's own
   order), list the account's models (W-121, W-123, W-124, W-127). Removes two leaf modules and
   four patches; fixes a user-visible HTTP 403.
2. Portable small fixes, one patch each: empty catalog re-probe (W-116), lifecycle reader without
   `O_NOFOLLOW` (W-129), query-reply probe skipped for non-tmux servers (W-131), the attach close
   code helper in `server/routes/terminal_attach.py` (the only in-body edit with no fingerprint).
3. The drafted command-text helper and the disabled-servers `FileLock` (branches above).
4. A picker extension list instead of the `agentGrouping.ts` condition (W-122), and an upstream
   rule for host-advertised ACP agents (W-133).
5. Larger seams that need a design pass: a pluggable terminal multiplexer backend (about nine
   runner/terminal patches), a process-tree spawn/terminate helper (`windows_shutdown.py`), and
   upstream `posix_only`/`requires_symlink` test markers (the fork's largest merge cost).

### Background items (do while long runs are going, never instead of step 1)

- Upstream PRs, from fork branches `fix/command-text-helper` (its earlier `server-rest`
  failure was a runner cancellation) and `fix/disabled-servers-filelock` (closes W-055 when
  merged). Find them with `gh pr list -R omnigent-ai/omnigent --author "@me"` and read
  maintainer comments with `gh pr view <number> -R omnigent-ai/omnigent --comments`. Answer
  only factual questions, and report anything needing a decision.
- Remaining v0.24 Windows gaps: W-082 (model-access launches use the tmux builder; needs a
  design) and W-095 (new shell-text call sites; waits on the command-text helper).

## Permissions

Allowed (maintainer, 2026-12-02 and 2026-12-03): local commits on
`windows-parity/v0.24-integration`; pushes to that branch and manual dispatches of the fork
workflows within the round budget; Integration, E2E and Docker with `publish=false`.

Not allowed: a PR or any change to `main`; WSL; force-push or history rewrite;
`--no-verify` on fork commits (it was allowed once, only for the upstream PR commits);
publishing Docker images; ending processes you did not start; new comments or PRs upstream
without asking.

## Working rules

- Keep upstream lines byte-identical; new Windows behaviour goes into `omnigent/_fork/` (a
  registry `Patch`) or a leaf module. Test-only platform marks go in
  `tests/_fork_platform_markers.py`, not in upstream test files.
- Never weaken tests, add blanket skips or reduce security to get CI green.
- `release-test-groups.json` and the pinned steps in `fork-release-ci.yml` are frozen
  against fixtures. New fork test files go only into the fork-owned lists (next to
  `test_native_resume_hint_windows.py`) and into `scripts/windows_safe_pytest.ps1`.
- `<workspace>` is the maintainer's local folder that holds the checkout, `_evidence`, `_scripts`
  and `_artifacts`; real local paths, internal host names, the installer and its URLs stay out
  of this public repository.
- Single checkout `<workspace>\omnigent`. Scratch and evidence
  go to `..\_evidence\v024-integration-20261202\`.
- Sub-agents: Haiku for bulk work, Sonnet for complex work. Verify their diffs yourself.
- Shell and search: follow "Windows shell and search" in `AGENTS.md` (native PowerShell,
  Grep and Glob tools first, `rg` or `git grep` in a terminal, no PATH edits).
- New docs carry no PR or issue numbers.

## Environment notes

- Commit env (PowerShell): `$env:PYTHONUTF8='1'; $env:UV_NO_SYNC='1'`, then loop `git add`
  and `git commit -s` up to 3 times; the line-ending hook fails the first attempt by design.
  The reference-policy hook rejects some product and tool names in new text, including
  test file names; use generic names.
- Local pytest: one process per test file with its own `--basetemp` under the evidence
  folder; use `.\.venv\Scripts\python.exe`.
- On this machine `bash` resolves to `C:\WINDOWS\system32\bash.EXE`, the WSL launcher, and
  `sh` is missing. `tests/inner/test_os_env.py::test_shell_impl_timeout_includes_exit_code`
  runs `shutil.which("bash")`, so the 2026-12-03 local sweeps started it (no output; it passes
  on CI with Git Bash). WSL is not allowed: before local sweeps, put
  `C:\Program Files\Git\usr\bin` first on PATH for that process, or deselect that test.
- Linux-flag emulation for marker checks: `-p linux_flags` with `PYTHONPATH` pointing at
  `..\_evidence\central-patches-20261202\plug`.
- Platform-marker audit: `audit-platform-markers.py --baseline-sha 0814a5599d516862ab6e1bfd5e5c09a31f76c559`.
- Upstream's own hooks need `.venv/bin/python` and do not run on native Windows.

## Open risks

- Round 5 sweep failure: fixed (step 1); round 6 confirmed the sweep runs to the end.
  Upstream v0.24 still terminates the Claude CLI on every close instead of
  disconnecting it (an upstream candidate in [UPSTREAM.md](UPSTREAM.md)).
- W-082: Claude model-access launches need a Windows design (they need a sandbox).
- W-055: disabling MCP servers does not persist on Windows until the upstream locking PR
  lands; the strict MCP test is marked `posix_only` in the registry meanwhile.
- Local only: `test_stale_liveness_cleanup_preserves_real_replacement` fails at the baseline
  too.
