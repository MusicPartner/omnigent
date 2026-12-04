# Upstream integration and contribution

Live upstream policy and watch list for the Windows fork. Current integration:
[RELEASE-INTEGRATION-0.24.md](RELEASE-INTEGRATION-0.24.md). Open items:
[OPEN-WORK.md](OPEN-WORK.md). Dated v0.20 and v0.17 upstream records:
[archive](archive/UPSTREAM-DIRECTION-0.20.md), [archive](archive/upstream-related-work.md).

## Policy

- Integration target: exact stable releases (current: v0.24.0, `0814a5599d516862ab6e1bfd5e5c09a31f76c559`). Do not adopt upstream main or unreleased PRs wholesale. Take narrow security backports only with evidence.
- Shared upstream files carry only: an append-only rebinding at module end, one call into a Windows leaf, or a generic portability fix proposed upstream. See [isolation rules](WINDOWS-ISOLATION-ROADMAP.md).
- Every generic fork fix should ship as an upstream-ready patch with a fail-before test. No export exists yet (OPEN-WORK W-038).
- Two drafts exist (command text, disabled-servers lock); the lock one was filed on 2026-12-03. Any further upstream PR needs the maintainer's go-ahead (OPEN-WORK W-028).

## Prepared pull requests

| Proposal | Upstream text | Fork impact | Status |
| --- | --- | --- | --- |
| One helper for host command strings and TOML values (`omnigent/command_text.py`); fixes Kimi hooks TOML and Codex MCP overrides for paths with `'`, `"`, `\` or emoji | [command-text-PR.md](upstream-prs/command-text-PR.md) | [command-text-integration-impact.md](upstream-prs/command-text-integration-impact.md): −22 source edits, −10 patches (net −7), about −250 to −330 fork lines | Drafted 2026-12-02; sending is a maintainer decision |
| Lock the disabled-MCP-servers file with the shared `filelock.FileLock` instead of `fcntl`, so `set_disabled` works on every host | [disabled-servers-lock-PR.md](upstream-prs/disabled-servers-lock-PR.md) | Part E of the same file: closes W-055 with no fork code | Filed upstream 2026-12-03 as an issue and a ready pull request from the fork branch `fix/disabled-servers-filelock` |

## Fork fixes that are upstream candidates

| Fork change | Commit | Upstream target | Status |
| --- | --- | --- | --- |
| Native file-edit originals: bounded read without `O_NONBLOCK` | `cecee1a4c` | `omnigent/inner/os_env.py` | Not filed (W-025) |
| Pane reaper probes the instance's own tmux target | `b6674b445` | `omnigent/runner/app.py` | Not filed (W-025) |
| Exclusive loopback binds on Windows | `f455ffc75` | `cli.py`, `host/local_server.py`, Claude bridge | Coordinate with upstream #11598 |
| TEMP and TMP passed to the runner | `736e10435` | `_platform.py` / connect allowlist | Comment on #10934 and #11596 |
| `PYTHONUTF8` set as Windows-only `setdefault` | `23ef2c6e9` | `cli.py`, host daemon test | Comment on #5852; `b71c1deea` unread |
| Windows user-shell inventory | none | n/a | Not started (W-043) |
| Portable fixes W-116, W-129 and W-131 (see OPEN-WORK) | see OPEN-WORK | see OPEN-WORK | Not filed |
| v0.24 `ClaudeSDKExecutor.close()` runs cleanup in a new task, so `_disconnect_client_state` always force-closes and terminates a live CLI instead of disconnecting it (the SDK then logs "Fatal error in message reader") | none (observation; the fork only made the Windows termination safe) | `omnigent/inner/claude_sdk_executor.py` | Not filed |

## Upstream items watched

Refresh state and ancestry before acting. Do not duplicate an open PR.

| Upstream item | Relation | Planned action |
| --- | --- | --- |
| #11596 runner TEMP | Overlaps fork B3 | Comment or co-author; propose closing as duplicate |
| #11597 helper scratch dir | Superseded by upstream #13957 (merged) | Comment |
| #11598 exclusive port binds | Overlaps fork B4 | Comment |
| #11609 attachments | Windows attachment edge cases | Offer TOCTOU answer; regression cases (W-044) |
| #10934 TEMP/TMP | Overlaps fork B3 | Comment |
| #8660 Git Bash | Fork keeps cmd.exe agent shell | No action |
| #5852 daemon stdio | Related to `PYTHONUTF8` (W-041) | Analyse `b71c1deea` |

Merged in v0.23 and not needed by the fork: #11606 (bridge data dir), #11495 (terminal query replies), #4475 (tzdata). Closed by the stale bot: #11590 and #11591 to #11595. Not merit decisions.

## Future release integration

1. Choose an explicit release SHA or tag.
2. Refresh the overlap measurement (`measure-conflicts.ps1`, see the [skill scripts](../../.claude/skills/omnigent-release-integration/scripts/README.md)).
3. Keep upstream implementations that satisfy existing contracts.
4. Replay only remaining fork behavior, in the leaf modules listed in the [topic map](../../.github/FORK_MAINTENANCE.md).
5. Validate platform capability and lifecycle contracts.
6. Publish a new integration branch without rewriting the previous one.

Before moving tests out of an upstream file, check the node-id references listed in the [skill lessons](../../.claude/skills/omnigent-release-integration/references/windows-lessons.md).
