# Windows support limits

What native Windows Omnigent supports, what it does not, and the evidence needed
before a limit can be called supported. Decision record:
[ADR](../windows-first-class-support-adr.md). Open work: [OPEN-WORK.md](OPEN-WORK.md).
Native Windows only; no WSL.

## Sandbox and egress

Windows uses Job Object process containment for agent process trees. It gives
cleanup and lifecycle control, not the hardened POSIX sandboxes. Source of truth:
`omnigent/inner/sandbox_capabilities.py`.

| Backend | Platform | Process containment | Filesystem isolation | Network isolation | Egress rules |
| --- | --- | --- | --- | --- | --- |
| `linux_bwrap` | Linux | Yes | Yes | Yes | Yes |
| `darwin_seatbelt` | macOS | Yes | Yes | Yes | Yes |
| `windows_jobobject` | Windows | Yes | No | No | No |
| `none` | Any | No | No | No | No |

- Agents run with the full user token. The Job Object gives process containment and an environment allow-list, not confinement; credential sharing (symlink, junction, hard link, Credential Manager key copy) is therefore same-user by design.
- Filesystem read/write policy is not hard-enforced.
- `allow_network: false` is not a guaranteed network deny.
- `egress_rules` and `credential_proxy` are unsupported until a backend forces all traffic through the egress proxy.
- Unsupported combinations fail closed during validation, before runtime, with an actionable message. Network, egress, credential-proxy, git_ssh and tcp_egress policy on `windows_jobobject` is refused rather than silently ignored. Check: a spec with `type: windows_jobobject` and `allow_network: false` must fail validation.
- Since v0.24 upstream refuses a sandboxed Claude SDK worker on `windows_jobobject` ("cannot enforce filesystem or network policy"). Claude model access, its owned worker environment and contained bundle skills (which need `O_NOFOLLOW` and directory-relative opens) are therefore not available on Windows (OPEN-WORK W-082, W-098).

## Terminals (psmux)

- Omnigent-managed terminals use psmux (`omnigent/terminals/psmux.py`). psmux 3.4 or later is required for native managed terminal sessions and optional for server-only use. `setup.exe` installs psmux 3.4 when it is missing or older; the MSI cannot run installers.
- Browser attach uses upstream's tmux control-mode bridge, as on Linux and macOS: output streams as `%output` events (measured keystroke echo about 15-30 ms through server, host and runner). It needs psmux 3.4 or later: on psmux 3.3.8 pasted prompts never reached Claude and panes died. Hosts warn at start; `omni prerequisites --fix` installs or upgrades it (or `winget upgrade --id marlocarlo.psmux -e`). Detach closes the websocket, not the psmux session.
- psmux answers `send-keys -H` with `%error command timed out` although the keys are typed; the bridge ignores reply blocks, so this is harmless.
- psmux exit status is a placeholder: exit 37 reports 0. Status is reported as unknown, not success (OPEN-WORK W-050).
- Terminal evidence: an unlocked desktop recording or screenshots showing attach, a typed command round trip (`Write-Output omnigent-windows-terminal-ok`), detach/reconnect, ended-session behavior, and colour/TUI rendering in control mode. Gated capture test: `tests/e2e_ui/windows/test_psmux_terminal_evidence.py` with `OMNIGENT_WINDOWS_EVIDENCE=1`. Artifacts go under `.pi/evidence/` and are attached to the PR, not committed.

## Native harnesses and shells

- `omni claude` and `omni codex` local terminal attach is not supported on Windows; use the web UI terminal.
- Seven native bridges paste with an untargeted `load-buffer`. psmux buffers are session-owned, so these paths are reported unavailable on Windows until a live check passes (`omnigent/native/windows_harness_gate.py`).
- Cursor on Windows is smoke-tested only (W-051).
- The agent shell is cmd.exe. The user-shell inventory is open (W-043).
- Claude debug capture and the Codex startup-prompt keep-alive are deferred (W-062, W-040).
- Pi: enabled Claude plugins contribute skills and packages on Windows, but not commands. Upstream skips them because Pi names a command after its file and `plugin:command` is not a legal Windows file name (W-097). Plugin metadata symlinks are refused by an `lstat` check before the open, which is not atomic like `O_NOFOLLOW`.

## Copilot sign-in

Credential order: a token configured through `omnigent setup` or the agent spec; then `COPILOT_GITHUB_TOKEN`, `GH_TOKEN`, `GITHUB_TOKEN`; then, on Windows, a stored `copilot login` session; then the `gh auth token` value. A stale `copilot login` entry wins over a working `gh` token, so run `copilot login` again if Copilot rejects a request.

## MSI updates

`omni upgrade` from an MSI release checks the download's SHA-256 and size against `latest.json` from the same `OMNIGENT_UPDATE_URL` (HTTPS only). Without `OMNIGENT_UPDATE_SIGNER` (a 40-character certificate thumbprint) that gives integrity only, not authenticity, and a warning is printed. Set the variable to require a valid Authenticode signature by that certificate.

## Links without Developer Mode

- No feature requires Developer Mode (the right to create symbolic links). Where upstream shares a home, skills or credentials through a symlink, the fork keeps the symlink when Windows allows one and otherwise uses a directory junction or a hard link (`omnigent/inner/windows_links.py`). Covered sites: Codex home directories, Kimi home, Pi agent resources and MCP file, Antigravity Gemini trees and framework skills in agent bundles.
- Codex `auth.json`: Codex follows only symlinks when it saves and replaces the file by rename, so a hard link does not survive a token refresh. Each launch syncs two logins of the same account by `last_refresh` (a refresh made in a private home is written back) and links the pair again (`omnigent/inner/codex_windows.py`).
- A hard-linked file stops tracking its source when a program saves the source by rename (some editors do). Without Developer Mode, Codex `memories_1.sqlite` is still copied into a private home (a snapshot), because hard-linking a SQLite database whose WAL file sits beside a different path risks corruption (OPEN-WORK W-112).

## Installer

`scripts/install_oss.ps1` has two explicit modes:

- **Release-pinned** from PyPI: `-Version <x.y.z>` installs `omnigent==<x.y.z>`; without it, the current published package.
- **Preview/from-source** with `-Repo <url>`: installs from a mutable ref and is labelled preview.

Prerequisites: PowerShell 5.1+ and `uv` (release installs); `git`, Node.js 22 LTS and `npm` (`-Repo`); psmux (3.4 or later) optional for server-only use. Repeat installs use `uv tool install --force`. Bundle install and uninstall are in [QUICKSTART.md](QUICKSTART.md). Bundles built before `windows_bundle_state.ps1` do not carry its safeguards.

## Tests

- The broad `-m "not posix_only"` Windows sweep is a required, blocking job in fork-release-ci (see [qa-matrix.md](qa-matrix.md)).
- POSIX-only coverage (pexpect/pyte, pty/termios/fcntl, tmux control mode, Unix signals, bwrap/seatbelt) stays on Linux, macOS or WSL2 for upstream's own runs, and is marked `posix_only`. The fork applies those markers from `tests/_fork_platform_markers.py`.
- TCP egress: 19 broker tests are `posix_only`; the 52 parser cases run on Windows.

## Not yet established

- Human acceptance A6 on Windows (OPEN-WORK W-008). Desktop artifacts are unsigned dev builds; GUI and signing acceptance are separate.
- TCP runner transport authentication is not needed now (decided 2026-12-02; OPEN-WORK W-045): the TCP runner has no auth and is used only when `OMNIGENT_RUNNER_TCP_BASE_URL` is set by hand; no production code sets it. Reopen if any code, installer or doc starts setting that variable.
- Windows user-shell inventory and lifecycle reads without POSIX fds (OPEN-WORK W-043, W-042).
