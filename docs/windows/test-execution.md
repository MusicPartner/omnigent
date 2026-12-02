# Native Windows test execution

How to run Windows-safe tests and how fork test markers are applied. The CI
levels and evidence rules are in [qa-matrix.md](qa-matrix.md). This file's path
is referenced by `.github/scripts/ci/assemble-windows-bundle.py`; keep it.

## Commands

From native Windows PowerShell:

```powershell
uv sync --locked --group dev
.\scripts\windows_safe_pytest.ps1 -StableOnly
```

Collection-only check (broad surface, catches import-time Windows regressions):

```powershell
.\scripts\windows_safe_pytest.ps1 -CollectOnly
```

Single psmux lifecycle test (also a hard CI check):

```powershell
uv run pytest tests/terminals/test_windows_psmux.py::test_windows_psmux_backend_launch_send_read_close -p no:cacheprovider -q
```

## Stable and broad execution

- **Stable subset** (`-StableOnly`): process/platform support, process manager, runner transport selection and routing, sandbox capability metadata, parser and validator fail-closed checks for unsupported Windows policy, PowerShell installer helper.
- **Broad sweep**: `pytest -m "not posix_only"`. Required in fork-release-ci.

## Fork platform markers

Upstream test files stay byte-identical where possible. Fork-added `posix_only`
markers live in one registry, `tests/_fork_platform_markers.py`, which is hooked
by one appended line in `tests/conftest.py` and validated by
`tests/test_fork_platform_markers.py`.

- Markers are applied before `-m` deselection.
- Stale node IDs fail the registry test; update the registry when a test moves or is renamed.
- Entries whose node IDs contain prohibited reference-policy terms are rejected. Keep those as decorators in the test file.
- Audit: `.github/scripts/ci/audit-platform-markers.py`.

## Before moving tests out of upstream files

Grep these for node IDs first, because pinned contract tests must not move:

- `.github/`
- `scripts/` (for example `scripts/windows_safe_pytest.ps1` node lists)
- `.github/scripts/ci/release-inputs.json` (`CONTRACT_TESTS`, compared against an immutable workflow)

## Promotion rule

A test group can move into the stable subset when:

1. It passes repeatedly on native Windows.
2. It has no dependency on real developer home-directory state.
3. POSIX-only assumptions are either fixed or marked `posix_only`.
4. Failure messages are actionable for missing optional Windows dependencies.
