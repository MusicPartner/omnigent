# Windows QA matrix

The validation contract for native Windows. CI jobs are in
`.github/workflows/fork-release-ci.yml` (manual dispatch; see
[FORK_MAINTENANCE](../../.github/FORK_MAINTENANCE.md)). Support boundaries are in
[SUPPORT-LIMITS.md](SUPPORT-LIMITS.md). Test commands are in
[test-execution.md](test-execution.md).

## CI levels

| Level | Signal | Blocking? | Purpose |
| --- | --- | --- | --- |
| Contracts | Terminal preparation contracts, Linux and Windows; contract-node check; marker audit | Yes | Shared launch and fork-tooling invariants |
| Focused Linux | Ruff, Windows integration surfaces, focused release test groups | Yes | Linux regressions in Windows seams |
| Native Windows | `Windows smoke + unit` (`windows.yml`), psmux lifecycle test, broad `-m "not posix_only"` sweep | Yes | Native Windows execution |
| Artifact | CLI bundle, desktop ZIP, clean wheel install, installer/uninstaller round-trip, checksums | Yes for a release record | Installable, source-matched bundle |
| Upstream Windows sweep | Upstream's `Windows (native)` signal | No | Optional extra signal |
| Manual QA | Transcripts and screenshots (below) | Yes for Windows feature PRs and release acceptance | Behavior CI cannot prove |
| POSIX parity | Upstream Linux/macOS CI | Yes | POSIX behavior unchanged |

The broad sweep was promoted to required: round 7 ran 5,641 tests with 0 failed and 317 skipped. Its skips are tracked by platform markers (`tests/_fork_platform_markers.py`), not by blanket skips.

## Windows-safe commands

Run from native Windows PowerShell:

```powershell
$env:OMNIGENT_SKIP_WEB_UI = "true"
uv sync --locked --group dev
.\scripts\windows_safe_pytest.ps1 -StableOnly
uv run pytest tests/terminals/test_windows_psmux.py::test_windows_psmux_backend_launch_send_read_close -p no:cacheprovider -q
.\scripts\windows_safe_pytest.ps1 -CollectOnly
```

POSIX-only coverage (`tmux`, raw PTYs, `termios`, `fcntl`, Unix signals, `pexpect`/`pyte`, bwrap or seatbelt) runs on Linux, macOS or WSL2 and carries `posix_only`.

## Manual QA by change type

- **Installer or setup:** fresh checkout; `uv sync --locked --group dev`; `uv run omnigent --help`; PowerShell transcript attached.
- **Terminal backend or attach:** start server and host from PowerShell; create a Windows-backed terminal; attach from the web UI; prove input and output round-trip; screenshot or recording. Smoke commands:

  ```powershell
  uv run omnigent server
  uv run omnigent host --server http://localhost:6767
  ```

  In the terminal: `$PSVersionTable.PSVersion`, `pwd`, `Write-Output "omnigent-windows-terminal-ok"`.
- **Runner or transport:** prove the preferred path and the fallback or error path; logs must name the selected transport; errors must be actionable.
- **Sandbox or containment:** document the supported capability; prove fail-closed behavior for unsupported policy, for example a spec with `type: windows_jobobject` and `allow_network: false` must fail validation with a message that Job Objects do not enforce network denial.
- **Docs only:** check links and command syntax; demo section `N/A`.

## PR evidence

Windows PRs include:

- [ ] PowerShell transcript with environment inventory (`$PSVersionTable`, `where.exe git uv python node npm psmux`, versions).
- [ ] Automated commands and results, including the targeted test command from the PR body.
- [ ] Browser attach screenshot or recording for terminal or UI work.
- [ ] Runner transport selection logs for transport work.
- [ ] Sandbox fail-closed output for policy work.
- [ ] Known gaps listed explicitly, especially any reliance on non-blocking signals.
- [ ] Evidence files stay under `.pi/evidence/` or another ignored directory; do not commit screenshots, recordings, transcripts or machine inventories.

## Promotion path

1. Keep the stable subset required through merge-ready.
2. Keep the broad sweep required in fork-release-ci; keep it green on the final SHA.
3. Move further Windows-safe subsets into the hard `Windows smoke + unit` job as each feature lands.
4. Record intentional changes to the fork workflow in its policy test, not by loosening the test (see [windows-lessons](../../.claude/skills/omnigent-release-integration/references/windows-lessons.md)).
