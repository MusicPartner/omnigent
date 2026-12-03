# Upstream proposal: lock the disabled-MCP-servers file with the shared cross-platform lock

Status: filed upstream on 2026-12-03 (issue, then a ready pull request from the fork branch `fix/disabled-servers-filelock`,
commit `8df282b96`; the multi-process writer test is also renamed there). Target: `omnigent-ai/omnigent`, branch `main`
(checked against upstream `main` `88e22ad55`, 2026-12-03). Part A is the issue text, part B the pull request
description in the upstream template, part C the exact change, part D the validation done for this draft, and
part E what the change means for the fork.

---

## Part A: issue

**Title:** `set_disabled` refuses to persist disabled MCP servers on hosts without `fcntl`

**Type:** Bug

### Observed impact

`omnigent/mcp_disabled_servers.py`, `set_disabled`, starts with:

```python
if os.name != "posix":
    raise DisabledServerWriteError("io")
import fcntl
```

On any host where `os.name` is not `"posix"`, disabling or re-enabling an MCP server always fails with
"Cannot update disabled MCP servers: io", so the choice is never saved. Reading the state file works everywhere;
only the writer is restricted. The restriction exists only because the writer locks the file with `fcntl.flock`.

The existing non-blocking native-Windows sweep in `.github/workflows/windows.yml` (`tests/inner`) runs
`tests/inner/test_codex_executor.py::test_strict_mcp_early_exit_keeps_disables`, which calls `set_disabled` and
errors there for this reason.

### Root cause

The rest of the codebase serializes file updates with `filelock.FileLock`, a core dependency
(`configuration_commands.py`, `harnesses/claude_native/bridge.py`, `harnesses/claude_native/lifecycle.py`).
`set_disabled` uses `fcntl` directly instead, and guards that with the `os.name` check.

### Expected

`set_disabled` works on every host the package installs on, with the same mutual exclusion between threads and
processes as today.

---

## Part B: pull request description (upstream template)

**Title:** `fix(mcp): lock disabled-server writes with the shared FileLock`

## Related issue

Closes #<issue number from part A>

## Summary

ELI5: saving "this MCP server is off" used a lock that only exists on some operating systems, so the save was
refused everywhere else. This uses the lock the rest of the project already uses, which works everywhere.

- `set_disabled` takes `filelock.FileLock` on the same `.lock` file instead of opening it and calling
  `fcntl.flock`, and drops the `os.name != "posix"` refusal.
- Nothing else changes: the in-process `_write_lock`, the read-modify-write sequence, the size limit, the
  `fsync`, the atomic `os.replace` and the `DisabledServerWriteError("io")` mapping stay as they are.
- On POSIX, `FileLock` is `fcntl.flock(LOCK_EX)` on the same lock file, so a process running the previous version
  and one running this version still exclude each other during an upgrade.

## Test Plan

- `uv run --no-sync pytest tests/test_mcp_disabled_servers.py tests/inner/test_codex_executor.py`
- New test `test_writer_waits_for_the_shared_file_lock`: while another holder has the lock file, a writer
  waits and the state is unchanged; after release the write lands.
- Existing `test_thread_writers_do_not_lose_updates`, `test_posix_writers_do_not_lose_updates` (6 spawned
  processes x 5 writes) and `test_failed_replace_preserves_previous_file` pass unchanged; the first two now also
  pass on hosts without `fcntl`.
- `ruff check`, `ruff format --check`, `pyrefly check`.

## Demo

- [ ] Visual demo attached below
- [x] Non-visual evidence provided below or in Test Plan
- [ ] Not applicable — no behavioral change

## Type of change

- [x] Bug fix
- [ ] Feature
- [ ] UI / frontend change
- [ ] Refactor / chore
- [ ] Docs
- [ ] Test / CI
- [ ] Breaking change

## Test coverage

- [x] Unit tests added / updated
- [ ] Integration tests added / updated
- [ ] E2E tests added / updated
- [ ] Manual verification completed
- [x] Existing tests cover this change

## Coverage notes

On Linux and macOS the lock is the same `flock` on the same file, so behaviour is unchanged; the thread and
multi-process writer tests pin the exclusion. The new test pins that writers honour any other holder of the lock
file.

## Release notes

- [ ] No — no noteworthy user-facing change.
- [x] Yes — include the entry in the Changelog section.

## Changelog

Disabling or re-enabling an MCP server is now saved on every supported host, not only on POSIX systems.

---

## Part C: the change

`omnigent/mcp_disabled_servers.py` (3 lines added, 6 removed):

```diff
 import tomlkit
+from filelock import FileLock
 from tomlkit.exceptions import TOMLKitError
@@ def set_disabled(key: ServerKey, disabled: bool) -> None:
     """Atomically update exactly one key, preserving unknown-to-inventory entries."""
     _validate(key)
-    if os.name != "posix":
-        raise DisabledServerWriteError("io")
-    import fcntl
-
     temporary: str | None = None
     try:
         path = global_config_path().parent / FILENAME
         with _write_lock:
             path.parent.mkdir(parents=True, exist_ok=True)
-            with path.with_suffix(".lock").open("a") as lock:
-                fcntl.flock(lock, fcntl.LOCK_EX)
+            # On POSIX FileLock is fcntl.flock on the same file, so it excludes older writers too.
+            with FileLock(path.with_suffix(".lock")):
                 entries = _read(path, for_write=True)
```

`tests/test_mcp_disabled_servers.py`, after `test_thread_writers_do_not_lose_updates`:

```python
def test_writer_waits_for_the_shared_file_lock(config_home):
    import threading

    from filelock import FileLock

    from omnigent.config import global_config_path

    key = ServerKey("claude", "lock_fixture")
    lock_path = (global_config_path().parent / FILENAME).with_suffix(".lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with FileLock(lock_path):
        writer = threading.Thread(target=set_disabled, args=(key, True))
        writer.start()
        writer.join(timeout=0.5)
        # Another holder of the lock file keeps the writer waiting.
        assert writer.is_alive()
        assert not is_disabled(key)
    writer.join(timeout=10)
    assert not writer.is_alive()
    assert is_disabled(key)
```

Optional, for clarity: rename `test_posix_writers_do_not_lose_updates` to
`test_process_writers_do_not_lose_updates`, since it no longer depends on POSIX.

### Compatibility and risk

| Topic | Assessment |
| --- | --- |
| Dependency | `filelock>=3.0` is already a core dependency in `pyproject.toml`. |
| POSIX behaviour | Same `flock(LOCK_EX)` on the same lock file; blocking with no timeout, as before. |
| Mixed versions during an upgrade | Both versions lock the same inode with `flock`, so they still exclude each other. |
| Errors | A lock failure raises `OSError`, which the existing handler maps to `DisabledServerWriteError("io")`. |
| Readers | Unchanged; `is_disabled` and `_read` never lock. On hosts that refuse to replace a file another process has open, a write that races a reader fails with `DisabledServerWriteError("io")` and can be retried, which is the existing failure mode. |

---

## Part D: validation of this draft (2026-12-03)

Run natively on Windows against a scratch worktree of upstream `main` `88e22ad55`, with no fork code:

| Selection | Before | After |
| --- | --- | --- |
| `tests/test_mcp_disabled_servers.py` + `test_strict_mcp_early_exit_keeps_disables` | 35 failed, 65 passed, 2 errors | 15 failed, 87 passed |
| Writer tests (thread, 6 processes, failed replace) + new lock test | failing | 4 passed, 3 runs out of 3 |

Every remaining failure is unrelated to the writer: 12 need symlink privilege (`WinError 1314`), 2 stop at the
signer `CODEX_HOME` privacy check, and `test_default_config_home` sets `HOME`, which Windows does not use for the
home directory. On Linux and macOS the change is the same `flock` call, so the existing suites cover it.
Evidence: `..\_evidence\v024-integration-20261202\w055\` (`before.txt`, `after-full.txt`, `change.diff`).

---

## Part E: effect on the fork once merged

- Open work W-055 closes: Windows users can persist disabled MCP servers, with no fork code.
- The fork-only `set_disabled_mcp_server` fixture in `tests/inner/conftest.py` can call `set_disabled` on every
  platform instead of hand-writing the state file.
- The marker-registry entry for `test_strict_mcp_early_exit_keeps_disables` keeps a `posix_only` marker with a new
  reason: after `set_disabled` succeeds, the test still needs a POSIX-private signer `CODEX_HOME`, which the fork
  refuses on Windows by design.
- No registry patch, no fingerprint and no upstream-file edit is needed now or after the merge.
