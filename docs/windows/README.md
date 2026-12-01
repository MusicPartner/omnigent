# Windows enablement documentation

For installation, upgrades, local connection, and initial smoke tests, start with [`QUICKSTART.md`](QUICKSTART.md).

This folder contains detailed Windows enablement material. The top-level decision
record is [`../windows-first-class-support-adr.md`](../windows-first-class-support-adr.md).

Current documents:

- [`RELEASE-INTEGRATION-0.23.md`](RELEASE-INTEGRATION-0.23.md) - current integration record and per-file merge plan for upstream v0.23.0 (planning; not yet merged).
- [`WINDOWS-ISOLATION-ROADMAP.md`](WINDOWS-ISOLATION-ROADMAP.md) - current A–E status, gated F–I census and measured handover.
- [`WINDOWS-ISOLATION-HANDOVER-2026-11-01.md`](WINDOWS-ISOLATION-HANDOVER-2026-11-01.md) - latest isolation handover.
- [`GATE-0-REVIEW-2026-11-02.md`](GATE-0-REVIEW-2026-11-02.md) - Gate 0 review.
- [`WINDOWS-INTEGRATION-MAP.json`](WINDOWS-INTEGRATION-MAP.json) - canonical owner register (IDs 1–37); not an exhaustive symbol census.
- [`ISOLATION-PLAN-0.20.md`](ISOLATION-PLAN-0.20.md) - v0.20 isolation plan.
- [`RELEASE-INTEGRATION-0.20.md`](RELEASE-INTEGRATION-0.20.md) (with [ledger](RELEASE-INTEGRATION-0.20-ledger.csv)) - v0.20 integration decisions and support limits.
- [`UPSTREAM-DIRECTION-0.20.md`](UPSTREAM-DIRECTION-0.20.md) - exact-stable rationale and upstream acceptance gates.
- [`ATTACHMENT-DELIVERY-PLAN.md`](ATTACHMENT-DELIVERY-PLAN.md) and [`PRIVATE-JOB-LAUNCHER-PLAN.md`](PRIVATE-JOB-LAUNCHER-PLAN.md) - open plans; treat as candidates until verified.
- [`QUICKSTART.md`](QUICKSTART.md) — install, upgrade, connect, smoke test, and uninstall.
- [`qa-matrix.md`](qa-matrix.md) — review gates, CI levels, manual QA, and PR evidence expectations.
- [`test-execution.md`](test-execution.md) — native PowerShell test workflow and stable/broad test split.
- [`e2e-evidence.md`](e2e-evidence.md) — expected end-to-end evidence package for Windows behavior.
- [`sandbox-egress.md`](sandbox-egress.md) — current sandbox and egress capability boundaries.
- [`sandbox-isolation-design.md`](sandbox-isolation-design.md) — future Windows isolation backend options and tradeoffs.
- [`installer.md`](installer.md) — PowerShell installer modes, prerequisites, and repeat-install behavior.
- [`psmux-browser-attach.md`](psmux-browser-attach.md) — Windows browser terminal attach fidelity boundary and evidence requirements.
- [`upstream-related-work.md`](upstream-related-work.md) — adjacent upstream workstreams and sequencing notes.- [`archive/`](archive/README.md) - superseded plans, handovers and dated records; do not use as current guidance.
The documentation should stay honest about support boundaries. If a behavior is
not equivalent to POSIX, document the limitation and the validation evidence
needed before calling it supported.
