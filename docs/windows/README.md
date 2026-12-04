# Windows documentation: reading order

Native Windows support for Omnigent (no WSL). Status as of 2026-12-04, branch
`windows-parity/v0.24-integration` (upstream v0.24.0).

## Start here

1. **Current handover:** [HANDOVER-CURRENT.md](HANDOVER-CURRENT.md). Read this first: state, CI budget, ordered next steps, rules.
2. **Release record:** [RELEASE-INTEGRATION-0.24.md](RELEASE-INTEGRATION-0.24.md). Merge, CI rounds, artifacts, human acceptance. The v0.23 record ([RELEASE-INTEGRATION-0.23.md](RELEASE-INTEGRATION-0.23.md)) is history.
3. **Open work:** [OPEN-WORK.md](OPEN-WORK.md). Every open, deferred and decided item, with IDs.
4. **Isolation roadmap:** [WINDOWS-ISOLATION-ROADMAP.md](WINDOWS-ISOLATION-ROADMAP.md). Isolation rules, gates, conflict measures and the current status section.

## Target set

| Topic | Document |
| --- | --- |
| Install, upgrade, connect, smoke test, uninstall | [QUICKSTART.md](QUICKSTART.md) |
| What is and is not supported | [SUPPORT-LIMITS.md](SUPPORT-LIMITS.md) |
| QA levels, manual QA, PR evidence | [qa-matrix.md](qa-matrix.md) |
| Native test commands and fork platform markers | [test-execution.md](test-execution.md) |
| Upstream policy, fork fixes to upstream, watch list | [UPSTREAM.md](UPSTREAM.md) |
| Requirements (P0 to P3) for upstream compatibility | [MusicPartner_Windows_Upstream_Compatibility_PRD.md](MusicPartner_Windows_Upstream_Compatibility_PRD.md) |
| Owner register (path fixed by tests) | [WINDOWS-INTEGRATION-MAP.json](WINDOWS-INTEGRATION-MAP.json) |
| Top-level decision record | [../windows-first-class-support-adr.md](../windows-first-class-support-adr.md) |
| Maintenance workflows and ownership | [../../.github/FORK_MAINTENANCE.md](../../.github/FORK_MAINTENANCE.md) |
| Release-integration skill (procedure, lessons) | [../../.claude/skills/omnigent-release-integration/SKILL.md](../../.claude/skills/omnigent-release-integration/SKILL.md) |

## Open plans (candidates until verified)

- [ATTACHMENT-DELIVERY-PLAN.md](ATTACHMENT-DELIVERY-PLAN.md): attachment contract and open acceptance.
- [PRIVATE-JOB-LAUNCHER-PLAN.md](PRIVATE-JOB-LAUNCHER-PLAN.md): signed private job launcher gates.
- [sandbox-isolation-design.md](sandbox-isolation-design.md): future isolation backends (design only, no decision).

## Archive

[archive/](archive/README.md) holds superseded plans, handovers and dated evidence, including the v0.20 integration record, the v0.20 upstream direction, the isolation plans and the 2026 fork-maintenance round logs. Use it for provenance only; it is not current guidance.

## Reading rules

- Verify live state before acting: branch, HEAD, `git status`, and GitHub run IDs. Documents record dated facts.
- Support claims need evidence. If a behavior is not equivalent to POSIX, state the limit and the evidence needed in [SUPPORT-LIMITS.md](SUPPORT-LIMITS.md).
- New text follows `AGENTS.md`: generic names, reserved example domains, concise comments.
