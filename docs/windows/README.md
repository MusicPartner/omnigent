# Omnigent on native Windows

This fork runs Omnigent natively on Windows (no WSL). Native terminals use psmux, the
Windows tmux equivalent.

## Install

- From the CLI bundle: run `INSTALL.cmd`. It installs `omni` with `uv` from the bundled wheels.
  `UNINSTALL.cmd` removes it.
- Run `omni setup` after installing to sign in to the agent CLIs you use.

## Files in this bundle

| File | Content |
| --- | --- |
| `WINDOWS-README.md` | This file |
| `TESTING.md` | Native test commands and the fork's platform markers |
| `PATCHES-BY-MODULE.md` (repository only) | Every fork patch grouped by upstream module |
| `WINDOWS-INTEGRATION-MAP.json` (repository only) | Owner register for shared files, checked by tests |

## Reading rules

- Verify live state before acting: branch, HEAD, `git status`, and GitHub run IDs.
- New text follows `AGENTS.md`: generic names, reserved example domains, concise comments.
