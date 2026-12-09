# Internal review: what the command-text PR would change for our upstream integrations

Audience: fork maintainers. Not part of the upstream submission. Companion to
[command-text-PR.md](command-text-PR.md). Measured 2026-12-02 at fork HEAD `1abb89d11`, release base
`refs/upstream-release/v0.23.0`, upstream dev `origin/main` `2691976ca`. Analysis data:
`_evidence/upstream-pr-20261202/analysis/` (classified hunks, patches, scripts); proposal checks:
`_evidence/upstream-pr-20261202/verify/`.

## 1. Why this PR and not another

All 149 remaining fork edits in upstream source files and all 86 registry patches were classified by what a
platform-neutral upstream change could remove.

| Candidate upstream change | Source edits removed | Registry patches removed | Upstream justification on Linux/macOS | Review effort |
| --- | ---: | ---: | --- | --- |
| **Command-text helper (this PR)** | **22** | **10 (net 7)** | **Fixes two real TOML bugs** | Low-medium, ~16 sites |
| Configurable multiplexer program | 17 | 6 | Weak (tmux is the only supported mux) | Medium-high, 33 files |
| Argv launch for probes | 6 | 10 | Moderate (security-sensitive) | Medium |
| Process-stop helper | 18 | 11 | Moderate (removes 5 copies) | High (`cli.py` churns) |
| Terminal backend seam | — | 9 | — | Rejected: upstream rewrote `terminals/registry.py` on `main` |

The command-text helper is the only candidate that removes a large share of fork edits **and** fixes defects
upstream users hit today, with byte-identical output elsewhere. That combination is what makes it acceptable
upstream.

## 2. Exact effect on the fork, if merged as proposed

### 2.1 Fork edits in upstream source files

The fork's edits in these files exist only to replace `shlex.*` with the fork's Windows-aware helper. With the
upstream helper in place, the fork adapts the helper once (section 2.2) and restores these files to the release text.

| File | Fork edits now | After | Note |
| --- | ---: | ---: | --- |
| `harnesses/kimi_native/credentials.py` | 6 | 0 | also fixed upstream (bug 1) |
| `inner/acp_executor.py` | 3 | 0 | `split_command` |
| `acp_cli_harnesses.py` | 2 | 0 | |
| `onboarding/openclaw_config.py` | 2 | 0 | |
| `runtime/workflow.py` | 2 | 0 | |
| `harnesses/hermes_native/bridge.py` | 2 | 0 | |
| `native/native_policy_hook.py` | 2 | 0 | |
| `inner/pi_executor.py` | 4 | 2 | the Pi spawn shim stays (not quoting) |
| `native/native_cost_popup.py` | 7 | 6 | mux prefixes stay (multiplexer theme) |
| **Total** | **30** | **8** | **−22 edits; 7 files back to the release text** |

Fork-wide: **149 → 127 edits (−15%)**; files carrying fork edits **46 → 39**.

### 2.2 Registry patches (re-verified at every upstream merge)

Removed (10): `codex_native.app_server._codex_route_turn_hook`, `inner.codex_executor._codex_router_hook_command`,
`update_check._pip_invocation`, `update_check._run_upgrade_command`, `update_check.IS_WINDOWS` (injected),
`native._native_resume_hint.format_native_resume_command`, the popup `shlex` proxy, the popup `shell_join`
injection, `cursor_native.bridge.build_hooks_config`, `codex_native.bridge.codex_mcp_config_overrides`.

Added (up to 3): Windows wrappers on `command_text.join_command`, `quote_argument` and `split_command`, keyed on
`consumer`. Net: **86 → 79 patches**; **10 fewer fingerprints** to re-check per merge. One of them,
`_run_upgrade_command`, is among the 11 fingerprints that already break against `origin/main`, so the v0.24 merge
gets one fewer review item.

### 2.3 Fork-owned glue code

Deleted outright: `omnigent/_fork/windows_cli_text.py` (69 lines), `omnigent/windows_update.py` (42),
`omnigent/native/windows_resume_hint.py` (33) = **144 lines**. Shrunk: `native/shell.py` (54 lines, keeps only
the Windows rules), parts of `native/windows_cost_popup.py`, `harnesses/codex_native/windows_native_patches.py`,
`inner/codex_windows.py`, `_fork/windows_codex.py`, `_fork/windows_cursor_bridge.py`, `_fork/windows_misc.py`.
Estimated total **250–330 fork lines** removed. The Windows quoting rules end up in one module behind three wrappers
instead of 10 patches plus 22 inline edits.

### 2.4 Tests

About **34 fork edits in 16 upstream test files** concern command strings (keyword classification, ±20%). Many
become unnecessary because upstream tests exercise the helper and the fork tests one adaptation point.
Fork-edits-in-tests: **742 → about 708**.

### 2.5 Merge conflicts

The trial merge against `origin/main` already has **no conflicts in source files** (15 conflicts: 6 version or lock
files, 9 test or web files), and this PR does not change that count. Its value is in the **steady-state cost**
of each merge:

- 22 fewer inline edits that must be re-read when upstream touches those 9 files. Four of them (`hermes_native/bridge.py`,
  `inner/acp_executor.py`, `inner/pi_executor.py`, `runtime/workflow.py`) changed on `main` since v0.23.0, so
  today they auto-merge but still need review.
- 10 fewer fingerprint checks.
- **New upstream call sites are covered automatically.** Upstream `shlex` call sites grew 123 (v0.22.0) → 132
  (v0.23.0) → 135 (`main`). Today every new host-consumed command string is a new fork edit or patch. With the
  helper, upstream code that uses it is correct on Windows without fork work. A follow-up lint, proposed in the PR
  as out of scope, would keep it that way.

### 2.6 Update after the v0.24 merge (2026-12-03)

- `acp_cli_harnesses.py` and `onboarding/openclaw_config.py` are back to the release text. Their two properties
  (`AcpCliHarness.login_command`, `OpenClawAgentEntry.command_line`) are now registry property patches in
  `omnigent/_fork/windows_cli_text.py`. Once upstream adopts the helper, those 2 patches are deleted instead of the
  4 inline edits in section 2.1.
- v0.24 added call sites that build shell text with no Windows transport (open work W-095): `pi_native/main.py`
  (`pi_version`), `inner/claude_model_access.py` (`shlex.split` of the helper command) and
  `policies/builtins/gitlab.py` (command tokenization). With the helper they need no fork work; without it, each
  needs a patch.
- The trial merge of v0.24 plus upstream `main` (2026-12-03) has 6 conflicts, all version or lock files.

## 3. What it does not solve

- Multiplexer selection (`tmux` literals: 17 edits, 6 patches, `native/windows_mux_shim.py`) is next in rank.
- Mid-body Windows branches in `claude_native/bridge.py` (21) and `inner/os_env.py` (9).
- Remote-sandbox commands stay `shlex`, correctly, in upstream and in the fork.

## 4. Risks to acceptance, and fallbacks

| Risk | Mitigation |
| --- | --- |
| Maintainers see `consumer` as Windows scaffolding | It is validated, documented as "which program parses the string", and justified by non-POSIX interactive shells. Fallback: accept without `consumer`; the fork then keeps 3 call-site patches (popup, resume hint, ACP login) and still removes 19 of 22 edits |
| Native Windows is not a supported development platform upstream | The PR never mentions Windows; it is motivated and tested only on Linux/macOS |
| PR waits for an issue and review | Part A is ready to file; the PR qualifies as a Bug fix with fail-before tests |
| Merged after v0.24 | Benefits apply from the first stable release that contains it; no fork change until then |

## 5. Fork steps once upstream merges it

1. At the integration that includes it, take upstream's versions of the 9 files in section 2.1.
2. Add the 3 wrappers on `omnigent.command_text` functions in a topic module; delete the 10 patches and the glue in 2.3.
3. Run `tests/test_fork_patch_guards.py`; refresh fingerprints only for the new wrappers.
4. Re-measure: expect 127 source edits, 79 patches.

## 6. Recommended follow-up PRs (ranked)

1. **Multiplexer program**: `resolve_cli_binary("tmux", env_var="OMNIGENT_TMUX")` plus a `mux_command(socket)`
   helper (17 edits, 6 patches, `windows_mux_shim.py`). Ship the pane-reaper target fix (`runner/app.py`,
   4 edits) separately as a tiny bug fix.
2. **Argv launch for probes**: `OSEnvironment.launch_command(argv)` (6 edits, 10 patches, about 340 glue lines;
   needs security review).
3. **Process-stop helper** in `inner/_proc.py` (18 edits, 11 patches).
4. **Micro-fixes with fail-before tests**: `getattr(os, "O_NONBLOCK", 0)`, `os.path.isabs` in
   `is_absolute_request`, `asyncio.to_thread(write_catalog)`, `try/finally` in the Codex teardown, project-key
   separators. Also comment on the existing open upstream PRs for exclusive binds, TEMP/TMP and UTF-8 instead of
   filing duplicates.
