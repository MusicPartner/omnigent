# Windows integration lessons

Reviewed 2026-12-01 against the v0.20 isolation pass and the merged v0.23 integration (`0086c554b`).
These are demonstrated lessons, not permanent dependency versions or claims of
support. Recheck the target's implementation.

## Isolation measurement {#isolation-measurement}

- Use the bundled [scripts](../scripts/README.md). Track conflicted files
  (`measure-conflicts.ps1`) and blocks per file (`show-conflict-hunks.ps1`)
  after each isolation step; file counts hide block reductions. v0.23 went from
  70 to 34 files; `claude_native/bridge.py` from 14 to 5 blocks.
- A neutral-looking edit (even a comment) adjacent to an upstream hunk recreates
  a conflict. Verify each edit with `show-conflict-hunks.ps1`.
- A clean textual merge is not semantic safety. In v0.23, 120 fork-modified
  files merged cleanly although upstream also changed them; `isolation-footprint.ps1`
  lists them for review. That review found a wrapper dropping a new upstream
  keyword argument and a Windows block referencing a removed local variable.

## Isolation seams and tests {#isolation-seams}

- Prefer, in order (since 2026-12-02):
  1. A registry wrapper in `omnigent/_fork/` (topic module `windows_*.py`) that wraps a whole upstream
     function, class or method. It is applied after import, reads the module's `IS_WINDOWS` at call time
     and passes through off Windows. Upstream files get no fork lines.
  2. One call into a leaf module (e.g. `omnigent/inner/codex_windows_env.py`,
     `omnigent/native/windows_tool_observer.py`) for a branch in the middle of an upstream body.
  3. A generic portability fix that is correct on every platform. Treat it as an upstream candidate.
  The earlier order (append-only `if IS_WINDOWS:` override, `if IS_WINDOWS:` rebinding after the wrapped
  function, and module-end rebinding) is superseded. Existing seams from that era stay until they are
  converted. Never copy an upstream function body into the fork.
- Wrappers and rebinding must forward unknown keyword arguments so new upstream
  parameters pass through. Overrides that rebuild one item of an upstream
  structure break when upstream adds items; prefer a single post-processing pass
  over the finished structure.
- Keep upstream lines byte-identical. Put fork imports on separate lines away
  from upstream-changed lines. Use module-qualified calls (`native_mux.x(...)`)
  rather than extending an upstream `from ... import (...)` block.
- Keep shared policy upstream-shaped and flag it as an upstream candidate rather
  than forking it (e.g. claude_native bridge prompt-ready marker, relay token,
  trust prompt injection, `runner/_entry.py` lifecycle).
- Fork-only tests go in sibling files (`*_windows.py`, `*_launch.py`,
  `*_fallbacks.py`) so upstream test files stay identical. Fork edits that are
  general fixes rather than Windows mechanics stay in upstream tests and are
  upstream candidates.
- Workflows: keep upstream `.github/workflows` files byte-identical where
  possible. GitHub Actions is enabled on the fork. Runs are dispatched manually
  (`gh workflow run <file> -R MusicPartner/omnigent --ref <integration branch>`),
  by the user or by an agent the user has authorized for the current task, and only
  the affected workflows. `fork-release-ci.yml` has no push trigger. It keeps `pull_request` and `workflow_dispatch`, and fork validation is run by manual dispatch. Upstream-owned workflow files on main are not edited: changes to main are out of scope for integration work, and every upstream sync would restore them. Main's workflow files carry no `schedule:` triggers (verified 2026-12-01; no scheduled run since 2026-10-20). A sync of main can start upstream push workflows: the 2026-10-30 and 2026-10-31 syncs did (CI, UI Preview and web Tests failed on 2026-10-30), and the 2026-12-01 sync started none. Fork-only workflows live in `fork-housekeeping.yml`,
  `fork-release-ci.yml` and `upstream-sync.yml`. `docker-build.yml`, `lint.yml`,
  `windows.yml` and `merge-ready/required.sh` still carried fork edits at v0.23.

- Superseded (2026-12-02): module-end append is not conflict-free, because upstream rewrites file tails (dev main
  rewrote the tail of `inner/terminal.py`, conflicting with a wrapper appended at file end). The registry removes the
  need for wrappers inside upstream files. Still dry-merge against the upstream ref (`git merge-tree --write-tree HEAD <upstream-ref>`;
  upstream is not a remote here).
- Before committing, check each touched upstream file with a 3-way `git merge-file` (base: the release tag; theirs:
  upstream main). For the whole tree use `git merge-tree --write-tree` with a temporary index. Files with CRLF in the
  working tree show whole-file conflicts in `merge-file`; normalise them to LF first.
- A leaf module that takes a module object types it as `Any`; pyrefly rejects attribute writes on `ModuleType`.
- A wrapper bound from a module must receive that module object (`sys.modules[__name__]`). Looking up `"omnigent.cli"` by
  name finds the wrong copy under `python -m omnigent.cli`.
- A wrapper that delegates to upstream after its own check must not let upstream evaluate that check again (TOCTOU), for
  example a daemon identity decided on Windows and then re-read on the POSIX signal path.
- Fork platform-marker registry `tests/_fork_platform_markers.py` (one line in `tests/conftest.py`; checked by
  `tests/test_fork_platform_markers.py`) replaces fork-added `posix_only` decorators in upstream tests. It applies markers
  before `-m` deselection and fails on stale node IDs; keep decorators for prohibited reference-policy terms.
- Before moving tests out of upstream files, grep `.github/`, `scripts/` (for example `scripts/windows_safe_pytest.ps1` node
  lists) and `.github/scripts/ci/release-inputs.json` (pinned `CONTRACT_TESTS`, compared to an immutable workflow). Pinned
  contract tests must not move.

## Central registry: merge-time procedure and test lessons (2026-12-02)

- Merge procedure: after merging an upstream release, run `tests/test_fork_patch_guards.py`. Each fingerprint
  failure means upstream changed a wrapped function. Review the wrapper first (raised and returned types, new
  keyword arguments), then update the fingerprint with `python dev/fork/print_patch_fingerprints.py`. Never update
  a fingerprint without the review.
- Emulate Linux flags locally before a CI round. A pytest plugin sets every omnigent `IS_WINDOWS` to False on
  Windows. Run the CI flag-patching test files with it and compare the result with a baseline tree. Round 16 matched
  the baseline this way.
- On Windows, run tests one file per process, each with its own `--basetemp`. A hang kills the process, and
  leftover temp folders lock a shared basetemp.
- A wrapper must read the `IS_WINDOWS` of the module the test patches. Round 16 failed because content search
  lost its own flag wrapper in a review fix (fixed in `50a9a3f7b`).
- Review agents must never kill processes by broad filters (for example by image name or a command-line pattern).

## v0.24 merge lessons (2026-12-03)

- Fork assertions in upstream tests break when upstream moves a private symbol. In v0.24 `_SEARCH_SCRIPT` moved to
  `omnigent/workspace_content_search.py` and its header gained fields. Compare against the public builder
  (`content_search_script(...)`), not a hand-written payload, so the assertion follows the module global the
  registry patches.
- A typing clean-up can change call shapes that contract tests pin. Round 1 failed because `parent_environment`
  became an unconditional `None` keyword. Pass optional keywords only when set (a `TypedDict` keeps that typed).
- Upstream can start validating arguments earlier. v0.24's registry rejects a sandbox override next to
  copy-on-write paths and checks cwd overrides before delegating, so fork contract tests need specs that allow them.
- Run `audit-windows-delta.py` with the pre-merge fork tip as `--fork-sha`. With the merge commit, the fork side
  includes all of upstream's changes and the overlap count is meaningless.
- The merge commit runs every hook. Set `PYTHONUTF8=1`, or custom-lint fails with `UnicodeDecodeError`. Run
  `pnpm install --frozen-lockfile` in `web/` when upstream added web dependencies. The reference-policy hook flags
  upstream's own text: check the fork-added text with `lint_reference_policy.py --base MERGE_HEAD`, then the
  maintainer commits with `SKIP=reference-policy` (the agent's permission policy blocks hook skips).
- Before calling a local failure new, run it on a temporary baseline worktree with the shared venv
  (`python -m pytest` from the worktree imports that worktree's `omnigent`; print `omnigent.__file__` to check), then
  remove the worktree.

## v0.24 CI rounds 5 to 7 lessons (2026-12-03)

- `os.kill(pid, CTRL_BREAK_EVENT)` for a PID that does not lead its own console group makes
  Windows break every process on the console, including the sender (exit `0xC000013A`, no
  traceback, no faulthandler dump). Send it only to children recorded as group leaders at spawn.
- An upstream lifecycle change can route live processes into fork-only code: v0.24 runs Claude
  `close()` in a new task, so it always force-closes. Review changed close paths of modules the
  fork touches, not only fingerprints.
- Upstream v0.24 refuses harness filesystem/network policy on `windows_jobobject`, and its
  launcher-runtime checks run only for `linux_bwrap`/`darwin_seatbelt`. Check such gates before
  accepting a sub-agent's "breaks every Windows install" claim.
- New upstream tests assumed `O_NOFOLLOW`, `dir_fd`, `mkfifo`, `geteuid`, `~user` errors, POSIX
  path strings and `echo` spacing. Scope them in the marker registry with a reason, and add a
  Windows sibling when the behaviour still applies on Windows.
- The broader sweep prints nothing after collection in the job log; pytest still writes the
  JUnit artifact when the job limit cancels it. Read the artifact.
- Local host: symlink tests need Developer Mode. A clone made before it holds tracked symlinks
  as text files (`git status` shows `T`; recreate with `git checkout-index --force`). On this
  host `bash` resolves to the System32 WSL launcher; put Git's `usr\bin` first on PATH.

## Historical intent and current ownership

- Recover v0.14's leaf-module, path, argv, hook, shutdown and native-env
  contracts before new extraction. Do not restore obsolete implementations.
  Original release-port records describe v0.17, not v0.19.
- Parent-environment forwarding, lifecycle tracing, centralized psmux readiness
  and current transport owners are later extensions. Map original intent and
  later contracts to the latest owner/tests separately.
- General fixes such as SSE, catalogs and shared UI are not Windows mechanics.
  Do not hide them inside platform adapters or revive upstream-covered drops.
- Retarget moved Claude/Codex test suites. Clean three-way applies can attach
  skip decorators to the wrong neighboring test; check owning symbols/markers.
- After a clean apply, compare the exact AST owning-symbol matrix and patch
  identity; a green merge does not prove a decorator or assertion stayed with
  its intended test. Parse the final YAML document after its last edit.
- SSE readiness changes require matching heartbeat frames in browser fakes.
  New UI areas need current feature-map registration.

## Terminal preparation and mux delivery

- Preserve current factory inputs, copy-on-write parent environments, lifecycle
  correlation, status wrapping and failure cleanup. In v0.19 a clean merge left
  psmux's launch override without upstream's optional program-status wrapper.
  Characterize both backends before sharing preparation; do not duplicate policy.
- P1/P2 now share `terminal_pane_environment` and
  `TerminalInstance._wrap_program_status`. Verify true consumers and patch
  identity before proposing another transport extraction; do not revive the
  already implemented preparation work as a new proposal.
- Reuse existing preparation helpers where semantics agree. For example,
  `terminal_pane_environment` already owns inherited overrides, exclusions,
  stale correlation removal, runner-secret stripping and UTF-8 locale defaults.
  Its locale behavior must be characterized before applying it to another path.
- Keep mux-specific argv, config/control mode, native executable resolution and
  Windows environment-removal wrappers in their leaves. Do not force tmux's
  multi-command argv or POSIX signal assumptions into psmux.
- Readiness predicates, caches, CLI guards and launch refusals must agree with
  actual capability; installed psmux is not unconditional support for all modes.
- Real psmux checks are serial with private `PSMUX_DATA_DIR`, owned sessions
  and `PSMUX_NO_WARM=1` when required. Never kill machine-wide process names.
- psmux 3.3.8 buffers were session-owned: untargeted `load-buffer` could follow
  another pane while targeted paste reached Claude. Target the load on Windows,
  not POSIX tmux; exercise two sessions and short/multiline/large data.
- psmux 3.4.0 custom `-S` paths namespace metadata. A guessed session `.port`
  file was wrong, not late. Capture the child's actual `TMUX` context instead
  of duplicating private hashing or adding waits.
- psmux 3.4.0 still exposes placeholder exit-status/cursor fields; upgrading
  the binary does not prove existing servers restarted or gained support.
- v0.19 Claude sends a focus-probe Space before clear-line keys. A raw reader
  records it while the editor clears it. Expect the exact prelude; do not strip
  arbitrary data to satisfy a payload check. A raw-reader fixture validates
  framed composer/focus/clear/paste bytes, not a real Claude session.

- psmux panes already default to `TERM=xterm-256color` (`show-options -g default-terminal`). Xanth's `tmux-256color` change
  is not needed for psmux.
- Seven native bridges paste with an untargeted `load-buffer`. psmux buffers are session-owned, so these paths are reported
  unavailable on Windows until a live check passes (`omnigent/native/windows_harness_gate.py`).

## Windows tooling gotchas and v0.23 risks

- The pre-commit mixed-line-ending hook can fail a first commit: re-stage and
  commit again. Do not use `--no-verify`.
- Windows PowerShell 5 turns git stderr warnings into errors under
  `$ErrorActionPreference='Stop'`. Use `Continue`, or run scripts with
  `powershell -NoProfile -ExecutionPolicy Bypass -File`. Filter "LF will be
  replaced" warnings and bound all output; oversized tool output has ended
  sessions. `pwsh -File` passes `'a','b'` as one string argument.
- Hook env needs `PYTHONUTF8=1`, `UV_NO_SYNC=1`, and PATH with Git bin,
  `.venv\Scripts` and Corepack shims. Write pytest results to JUnit files;
  long background terminals can lose console results.
- Tests leave stray `C…pytest-of-…` folders at repo root. Remove them before
  committing. Never delete a result directory a still-running test owns; use a
  fresh run name instead.
- v0.23 moved the Claude pane-liveness probe from `list-panes` to
  `display-message -p '#{?pane_id,#{pane_dead} #{pane_dead_status},missing}'`.
  psmux 3.4.0 answered `0 0` for a live pane and exited non-zero for a missing
  pane; a dead pane with `remain-on-exit` was not proven. Keep the mux argv and
  exit-status mapping in `omnigent/native/mux.py`.
- The Windows evaluate-policy hook intentionally omits the v0.23 relay-curl and
  policy cache; record this as a parity decision. New upstream `curl`/`sh` hooks
  need a Windows transport before Windows hook settings are complete.
- v0.23 integration CI (six fork rounds) failed almost only on fork test drift:
  fakes that miss a new upstream call (`asyncio.to_thread`, `record.pid`), fork
  assertions on old payloads, and v0.23 tests assuming `/tmp`, mode bits, `sh`
  helpers or exact argv. Before dispatching, run every fork-release test group
  locally on Windows and read Linux-only errors from the same group; it is
  cheaper than one CI round per drift class.
- Silent semantic drift hides in Windows leaf wrappers: v0.23 added a
  `_GatewayAuthTimeout` fallback that the Windows Pi auth leaf never raised. For
  every append-only override, diff the upstream function's raised/returned types
  between releases, not only its signature.
- Upstream parametrizing a contract node changes its collected ids. Accept it
  only through a target-SHA-pinned expansion fixture
  (`compare-contract-nodes.py`), never by loosening the exact node diff.
- An E2E UI failure is not a merge regression until upstream's own scheduled
  run of the same test is checked (`gh run list -R omnigent-ai/omnigent
  --workflow e2e-ui.yml --event schedule`). The fork runs UI shards serially,
  so tests that leave mock LLM queues behind can break later tests.
- psmux 3.4.0 answers the v0.23 single-call `list-panes -F ... ; capture-pane`
  (live `0 0`, retained dead pane `1 0`, missing target exits 1); exit status
  stays a placeholder. psmux terminals carry no owner claim, so the upstream
  orphan sweep never reclaims them.

- On Windows two sockets that both set `SO_REUSEADDR` can bind the same port, and a probe with `SO_REUSEADDR` can hand out a
  running uvicorn port. Use `SO_EXCLUSIVEADDRUSE` (`host/windows_sockets.py`); rebinding after server-side TIME_WAIT still
  works.

## Shell consumers and hooks

- Prefer executable plus literal argv for probes and cleanup. Avoid Windows
  Store `python3` aliases and nested `cmd /c` quoting for paths with spaces.
- Select quoting for the actual consumer: subprocess, cmd, PowerShell and Git
  Bash differ. Do not switch all native commands to PowerShell or add a new
  PowerShell prerequisite. Prefer native executables over corrupting npm shims.
- Exercise spaces, Unicode, quotes/JSON, multiline/metacharacters, stderr and
  exit codes. Use Windows `.CMD` frontend-tool entrypoints, not POSIX shims.
- Canonical hook settings and lifecycle gates stay with upstream's owner.
  Windows adapters transport them. Forward current readiness/hook keyword
  contracts, including newly added options in observers/stubs.
- Treat hook keywords as transport contracts. Exercise the canonical owner and
  its actual consumers instead of encoding a generic proposal as policy.
- Gateway command helpers must use their actual shell and owned-process
  cleanup. Keep missing-profile/credential refusals explicit and redacted.

## Lifecycle and isolation boundaries

- A child may ignore CTRL_BREAK. Retain PID-identity census and bounded
  escalation rather than returning after a successful signal alone.
- Interruption, Stop Session, UI resume and desktop Quit are different paths.
  Close failures must remain observable and replacement ownership preserved.
  An independent CLI must survive another instance's shutdown.
- Preserve `create_exec_launcher(...)->str`. The rejected distlib candidate
  spawned before job assignment; demonstrating its escape was not adoption
  success. The later private-job candidate was opt-in/unsigned in v0.17
  evidence. Inspect current selector/packaging before claiming defaults,
  signing or architecture support.
- Job Objects provide containment/cleanup, not filesystem or network isolation.
  Preserve brokered signer and unsupported backend refusals. POSIX permission
  checks cannot simply become a Windows ACL-only isolation claim.
- Separate fixture portability from support: private-path, Unix socket and
  POSIX mode assumptions should not prevent portable routing/lifecycle tests.
  Narrowly scope actual Unix broker cases; keep parser and Windows-refusal cases.
  Skip symlinks only for actual missing capability/privilege.
- Attachment caches require private ACLs, safe handles/junction behavior,
  reuse and cleanup. Mock cache tests do not prove vendor sandbox reads.
- Native Claude completed-output delivery is not live output streaming. Do
  not revive the previously rejected custom output-streaming tool.

## Reliable fixtures, evidence and installers

- Use write-then-rename for generated PID/readiness/result files when existence
  means completion. File creation alone exposed empty content in CI.
- Use causal barriers: a real reply proves post-refusal input recovery better
  than a cosmetic toolbar. Streaming follow-ups use keyboard queuing; clicking
  the current Interrupt action would test a different journey.
- Independent harness clients must use actual TCP/UDS endpoints and auth,
  not assume `AF_UNIX`. Keep faults/assertions visible and reuse nearby helpers.
- Completed JUnit can be authoritative when console output truncates after
  collection. A passing family is not a passing whole job; a retry pass does
  not prove the prior root cause. Report actual test cases separately from
  suite-attributed counts (including subtests), and distinguish skips.
- For accepted model requests, assert the real request marker/wire model and
  allowlisted `anthropic-beta` context header, not invented CLI transcript
  fields. A rejected HTTP 400 `invalid_input` draft instead requires actionable
  UI, preserved input, no accepted-message bubble and no model forwarding.
- Keep fixture isolation explicit (`HOME` and `USERPROFILE` in temporary
  directories), and verify required utilities such as `rg` before relying on
  them. A raw C checkout's CRLF-sensitive hash is not its Git SHA or executable
  hash.
- Validate installer arguments before PATH writes. The bundle installer
  rejected option-looking install paths and scoped `UV_SYSTEM_CERTS` with
  restoration/opt-out; do not disable TLS verification.
- Check all executable resolutions: old PATH entries once masked an upgrade.
  Exercise idempotent installation/uninstall in disposable prefixes, never the
  user's real PATH or installation merely to reproduce a test.
- Verify immutable source SHA, wheel/core/client/UI versions, bundled modules
  and desktop build mode. Older runs remain older-SHA evidence; explicitly
  demonstrate unchanged input closure when reusing their results.
- Respect content-policy denials and shared push budgets. Unverified manual
  command fragments and blocked worker reports are not check passes.

- Hand-written owner-claim fixtures must use the production writer (`owner_claim.write_owner_claim`). Linux requires a
  matching boot id and Windows has none, so a hand-written claim passes locally and fails on Linux CI.

## Human acceptance

Start an explicitly identified artifact/checkout with isolated state and use its
printed UI URL. Back up real config/data before an upgrade; do not downgrade
against a migrated database without restoring its backup.

1. Verify executable path, version/source, local host and relevant remote host.
2. Exercise another drive, spaces/Unicode, breadcrumbs and worktrees.
3. Start fresh Claude/Codex/Copilot sessions with supported economical models;
   check trust/startup, rendering, cursor, Escape and resize as applicable.
4. With two owned panes, exercise short, multiline and large chat delivery.
5. Run native PowerShell `Start-Sleep -Seconds 30`, Stop Session, then send
   another chat message without manually opening the terminal to wake it.
6. Keep an independent CLI alive, quit the desktop and verify only owned work
   exits. Do not infer this from a turn-interruption test.
7. Verify small image/ZIP reads, Stop/resume and reuse in the actual vendor
   sandbox. State unperformed checks instead of inferring them from mocks.

## Workflow policy and delegated edits

- The fork workflow policy test (`tests/scripts/test_fork_release_tooling.py`) pins `fork-release-ci.yml` against an
  immutable baseline. Acknowledge intended changes in its `changed_commands` and `expected_additions`; do not loosen it.
- Delegated sub-agents: give each one disjoint file ownership. Commit only after all editing agents finish, because pre-
  commit stashes unstaged files during hooks.
- pre-commit also runs on untracked files, so pyrefly sees the whole tree: commit only when no agent is editing. A failed commit
  leaves its files staged; check that the index is empty before the next commit.
