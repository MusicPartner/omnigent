# Stable release plan: Windows fork on v0.24 (handover, 2026-12-06)

Read this first in a new session, then [DEV-LOOP.md](DEV-LOOP.md) (how to work) and
[OPEN-WORK.md](OPEN-WORK.md) (every tracked item). Deployment specifics (server, hosts,
registry, artifact folders) are in the maintainer's internal notes outside the repository.

## Snapshot

| Item | State |
|---|---|
| Branch | `windows-parity/v0.24-integration`, release commit `7332e8983` (docs commits may follow) |
| Release candidate | `0.24.0+win.20261206.2`: container, MSI (`0.24.0.1206`) and setup.exe built from CI round 37 |
| CI round 37 | Fork release validation, Lint, Integration, E2E, Docker build green; E2E UI only the 4 known upstream-baseline failures (one flaky case passed on re-run) |
| Deployed | Server runs the `.2` container; both Windows hosts run the `.2` client |
| Live check | Against the `.2` server every group passed on both hosts in per-group runs (host A 106 checks with only the since-fixed Codex-credit and test-design failures; extra groups 27 + 36 checks, no failures); the consolidated final run was stopped by memory exhaustion (W-176) |

## Main goals and their verified state

1. **Isolate the Windows changes** (leaf modules attached through the patch registry,
   upstream files byte-identical where possible). Measured against `v0.24.0`:
   - 398 files added (fork leaves, tests, docs, workflows), 204 upstream files modified;
     of those, 42 are product Python files under `omnigent/` (533 added, 207 removed
     lines in total); the rest are tests (≈100), web (≈25) and workflows/docs.
   - 179 registry patches over 84 upstream modules from 21 topic files; 138 are
     fingerprinted, 41 are not (W-091). 99 fork leaf modules.
   - Gap: one older patch (`runner._entry._handle_loop_exception`) never applies in a real
     runner because `_entry` runs as `__main__` (W-173); new runner hooks therefore patch
     imported modules (`serve_tunnel`), see `runner/fork_primary_session_exit.py`.
   - Status: **met for v0.24, reduction continues** (W-018, W-021, W-023, W-087, W-101).
2. **Ship releases (installer and container).** `.2` is built, verified (provenance
   `source_sha`, wheel hashes, MSI hash in the update manifest) and deployed. Status:
   **met** once the update folder is uploaded (step 2 below).
3. **Propose the integration upstream.** 11 upstream PRs prepared (10 open, all out of
   draft; 1 ready but blocked by an apparent 10-open-PR limit) and 11 issues (1 closed as a
   duplicate). None merged yet. Upstream merged nothing since v0.24.0 that replaces a fork fix
   (W-174). Status: **in progress, waiting on maintainers**.
4. **Keep a status report.** [OPEN-WORK.md](OPEN-WORK.md) (W-001 to W-175),
   [HANDOVER-CURRENT.md](HANDOVER-CURRENT.md), this plan and [DEV-LOOP.md](DEV-LOOP.md).
   Status: **met**.

Production readiness (2026-12-05/06 review and live checks): the whole fork delta was
reviewed; every finding was fixed or recorded (W-166, W-167). The first live worktree check
found and fixed four Windows bugs (W-168 to W-171). The upstream Windows test sweep found no
product bug (W-173).

## What is left before the stable release

| # | Step | Owner |
|---|---|---|
| 1 | Final full live check on both hosts with every group, at lower concurrency (`--concurrency 2`) after the leak work in W-176; the consolidated run on 2026-12-06 was stopped by memory exhaustion (the per-group runs had passed) | agent |
| 2 | Upload the staged update folder: release folder first, check the MSI SHA-256 from the URL, then `latest.json` | maintainer |
| 3 | Confirm `omni --version` on both hosts shows the `.2` build (11:18Z, 2026-12-06) | maintainer |
| 4 | Decide whether `.2` becomes `latest` for the container (not changed so far) | maintainer |
| 5 | Remove the live-check leftovers on the second host's workspace (folders `fileio-*`, `lc wt repo *`) | maintainer |
| 6 | Human acceptance (W-008): a normal working day on both hosts with Claude, Codex, Copilot sessions, worktrees, terminals and an update from `.4` to `.2` | maintainer |

**Fix first (W-176, fixed in code):** the memory exhaustion seen during live checks. The runner's parent-death watcher survives a failing probe, the Windows host stops runners whose session is gone (seen live), and live-check closes each group's sessions before the next group, so a full run holds one group's sessions (about 0.9 GB each). The full local live check passes on the dev stack.

**Also fix first (W-177, fixed in code):** pasted images and file attachments never reached the agent on a host where Codex's Windows sandbox has run, because the sandbox's Modify grants on `~/.omnigent` made the attachment cache fail its ACL check. The Windows cache now defaults to `%LOCALAPPDATA%\OmnigentPrivate\attachments`; the live-check group `images` passes on the local dev stack.

Apart from W-176 and W-177 there is no open code blocker. If step 6 finds a problem, fix it with the loop in
[DEV-LOOP.md](DEV-LOOP.md) and ship `.3`.

## Backlog after the stable release (prioritised)

**P1, user-visible or risk:**
- W-167: the web fork/resume dialogs lowercase a Windows workspace (fork web change) and
  show a false "different directory" warning; cp1252 files are shown decoded but saved as
  UTF-8 from the web editor (upstream PR #9441 may fix the latter).
- W-173: run more upstream tests on Windows in CI (833 test files are outside the Windows
  job; ~190 fail on Windows for test-side reasons: text-mode fixtures write CRLF, fixtures
  miss the `prompt-ready` marker, `HOME` instead of `USERPROFILE`). Fix or mark them, then
  widen the job's file list.
- W-106 to W-109: hardening gaps (sandbox `.cmd` launcher, junction-blind containment
  checks, missing ACL checks on some private directories, Job Object limits).
- W-139, W-159: MSI size and update time (~16,500 files).

**P2, fork footprint (before the v0.25 merge):** W-018 and W-087 (fork edits in upstream
test files), W-021/W-022 (one mux helper), W-023 (integration map), W-091 (unguarded
patches), W-090 (other `python -m` entry points), W-101 (footprint plan).

**Upstream:** answer reviews on the open PRs; open the worktree-path PR (#16208) when a slot
frees; watch #13813, #9441, #15314, #11483, #5852, #12453, #10727 (W-174); candidates W-170
(runner drain) and W-171 (bridge retries) once maintainers respond.

**Deferred by decision:** vendor-specific deployment work, signed launcher and hardened sandbox
(W-063 to W-068), Cursor acceptance (W-051), ARM64.

## Rules a new session must keep

- Work only on the integration branch; no PRs or changes to `main`. Commit with
  `git commit -s` with no AI attribution trailer (AGENTS.fork.md); never `--no-verify` or `SKIP=`.
- Commit identity is the GitHub noreply address only; guard hooks in the fork checkout and
  the WSL upstream clone refuse anything else. Privacy-scan every upstream PR, issue and
  comment before posting, and chain the push on the scan.
- Upstream PR branches are committed and pushed only from the WSL clone.
- Follow [DEV-LOOP.md](DEV-LOOP.md): local dev stack and live check first, then one CI
  dispatch, container at Docker-green, installer last; every CI watch must detect stalls.
- Containers with Podman only, pushed by the maintainer; no browser verification; do not end
  processes you did not start.
