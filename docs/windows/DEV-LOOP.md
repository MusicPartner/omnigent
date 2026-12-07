# Windows fork development loop

The fast loop for fixing and verifying the Windows fork. Verification happens on real
sessions before and while CI runs, not after it. CI confirms; it does not discover.

Measured on the v0.24 integration branch (2026-12-06): Docker build 12 min, Lint 7 min,
Integration 3 min, E2E 16 min, E2E UI 35 min, Fork release validation 43 min (Windows tests
35 min, then the client bundles).

## 0. Prepare a clone or worktree (once)

Run `just prepare-checkout` once in every fresh clone and every new git worktree, before the
first commit. A worktree must not reuse another checkout's `.venv` or `node_modules`: the
`pyrefly` hook then resolves `sdks/` to the other checkout and the lint hook breaks.

It does the following, and is safe to run again:

- On Windows: sets `core.autocrlf=false` and `core.longpaths=true` locally. With a clean tree it
  re-checks out the files so they are LF; with changes it only warns and rewrites nothing.
- `uv sync --extra all --group dev` into this checkout's own `.venv`.
- `pnpm install --frozen-lockfile` (through corepack when `pnpm` is not on PATH).
- Installs the git hooks when they are missing.
- Prints a short summary and exits non-zero if a step failed.

## 1. Fix (minutes)

- Change the code, add or extend the unit test next to it.
- Run the smallest relevant tests locally on Windows, including upstream tests for the area
  you touched: the Windows CI job runs a selected file list, so upstream tests outside it are
  only exercised here (the worktree path bug was found this way).

## 2. Verify on the local dev stack (minutes)

- Restart the local stack so the server, host and runners load the new code:
  `dev-local.ps1 -Action Restart -Port 6767` (outside the repository).
- Run the live check against it with every group that touches the change, and before a
  release all of them: `live-check.py --include approvals,policies,extra` (extra groups live in
  `live_groups\`, one module per feature area).
- Read failures in the local server and host logs; fix and repeat steps 1-2 until clean.

## 3. Push and start CI (one dispatch)

- Commit and push only when step 2 is clean. Dispatch all workflows at once: Docker build,
  Fork release validation, Lint, Integration, E2E, E2E UI.
- Watch every run with a watcher that ends on any failed job, on completion, and on 20
  minutes without a change. Check within 3 minutes that each dispatched run has jobs; a run
  that stays queued is a stuck run, not a slow one.

## 4. Container first (about 12 minutes after the dispatch)

- When the Docker build is green and the change touches server code, publish the container
  at once; do not wait for the other workflows.
- Verify against the deployed server right away:
  - installed clients on both hosts: full live check (server-side behaviour);
  - the repo code as a host on the deployed server (stop the installed host on that machine,
    start `omnigent host --server <url>` from the repository): full live check including
    `extra` (client-side behaviour before an installer exists).

## 5. Installer last (about 45 minutes after the dispatch)

- When Fork release validation is green, build the installer from its bundles, install it on
  both hosts and run the full live check once more on the installed clients.
- E2E UI and the other suites gate the release record only; known upstream-baseline
  failures are listed in the release notes.

## Rules

- Never end a work session with a pending CI run and no active watcher.
- A failure found in steps 4-5 goes back to step 1; it is fixed and verified locally before
  the next dispatch.
- Run independent work in parallel: test sweeps, new live-check groups and log triage go to
  separate sub-agents with one file each, so they never edit the same file.
