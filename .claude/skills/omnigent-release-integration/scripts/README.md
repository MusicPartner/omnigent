Helper scripts for isolation measurement and baseline-relative testing. They are read-only
with respect to Git refs and the working tree, write only under `-OutDir`, and run from any
directory inside the checkout. Use PowerShell 7 (`pwsh`) for `run-tests-per-file.ps1`; the
others also run under `powershell -NoProfile -ExecutionPolicy Bypass -File`.

| Script | Purpose |
| --- | --- |
| `measure-conflicts.ps1 -Target <ref> -OutDir <dir> [-Label X] [-Exclude <paths>]` | Dry-merge HEAD plus uncommitted edits with the target; list conflicted files |
| `show-conflict-hunks.ps1 -Path <file> -Target <ref> -OutDir <dir>` | Per-file conflict block count and blocks (base defaults to the actual merge base) |
| `isolation-footprint.ps1 -Target <ref> -OutDir <dir> [-ConflictList <file>]` | Fork footprint and the clean-merging overlap list that needs a semantic audit |
| `run-tests-per-file.ps1 -Name <run> -Tests <paths> -OutDir <dir> [-Baseline <run>]` | One pytest process per file; JUnit summary and failures new relative to a baseline run |
| `python -I upstream-delta-scan.py --previous <tag> --target <tag> [--fork <ref>] --out <file.md>` | Before merging: new modules, test growth, platform-sensitive additions, changed patched modules and overlaps, for the Windows impact ledger (standard library only, about 10 s) |

Audit scripts (run from the repository root; they live under `.github/scripts/ci/`):

| Script | Purpose |
| --- | --- |
| `audit-platform-markers.py --baseline-sha <sha>` | Platform marker ownership against the pinned upstream test sources |
| `audit-windows-contracts.py` | Explicit Windows boundary contracts and required JUnit cases |
| `audit-windows-delta.py` | Review-only owner and path overlaps across Windows integration refs (reads the owner register) |
| `compare-contract-nodes.py` | Baseline and candidate contract node IDs; allows only pinned parametrized expansions |
