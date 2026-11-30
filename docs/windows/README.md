# Windows enablement documentation

For installation, upgrades, local connection, and initial smoke tests, start with [`QUICKSTART.md`](QUICKSTART.md).

This folder contains detailed Windows enablement material. The top-level decision
record is [`../windows-first-class-support-adr.md`](../windows-first-class-support-adr.md).

Use this folder as the product/engineering workspace for native Windows support:

- [`WINDOWS-ISOLATION-ROADMAP.md`](WINDOWS-ISOLATION-ROADMAP.md) - current A–E implementation status and gated post-plan F–I census, simplification review, approved batches and measured handover.
- [`WINDOWS-INTEGRATION-MAP.json`](WINDOWS-INTEGRATION-MAP.json) - canonical owner register covering original IDs 1–31 and maintenance IDs 32–37; broad boundary coverage is not an exhaustive symbol/consumer census.
- [`UPSTREAM-DIRECTION-0.20.md`](UPSTREAM-DIRECTION-0.20.md) - exact-stable rationale, dated upstream PR states, scoped security backports and next-release Windows acceptance gates; not candidate validation.
- [`ISOLATION-PLAN-0.19.md`](ISOLATION-PLAN-0.19.md) - v0.14 contract review mapped to the validated v0.19 baseline; contract tests/primitives first, shared terminal preparation second. Runtime work is not started.
- [`RELEASE-INTEGRATION-0.19.md`](RELEASE-INTEGRATION-0.19.md) - integration decisions, immutable evidence links and support limits.
- [`PARITY-NEXT-STEPS.md`](PARITY-NEXT-STEPS.md) — remaining launch fixes, evidence, options and decisions.
- [`IMPLEMENTATION-PLAN-2026-10-09.md`](IMPLEMENTATION-PLAN-2026-10-09.md) — delegated implementation, verified outcomes and blocked adoption gates.
- [`UPSTREAM-DIRECTION-2026-10-09.md`](UPSTREAM-DIRECTION-2026-10-09.md) — upstream evidence, revised decisions and future merge risks.
- [`QUICKSTART.md`](QUICKSTART.md) — install, upgrade, connect, smoke test, and uninstall.
- [`qa-matrix.md`](qa-matrix.md) — review gates, CI levels, manual QA, and PR evidence expectations.
- [`test-execution.md`](test-execution.md) — native PowerShell test workflow and stable/broad test split.
- [`e2e-evidence.md`](e2e-evidence.md) — expected end-to-end evidence package for Windows behavior.
- [`sandbox-egress.md`](sandbox-egress.md) — current sandbox and egress capability boundaries.
- [`sandbox-isolation-design.md`](sandbox-isolation-design.md) — future Windows isolation backend options and tradeoffs.
- [`installer.md`](installer.md) — PowerShell installer modes, prerequisites, and repeat-install behavior.
- [`psmux-browser-attach.md`](psmux-browser-attach.md) — Windows browser terminal attach fidelity boundary and evidence requirements.
- [`upstream-related-work.md`](upstream-related-work.md) — adjacent upstream workstreams and sequencing notes.

The documentation should stay honest about support boundaries. If a behavior is
not equivalent to POSIX, document the limitation and the validation evidence
needed before calling it supported.
