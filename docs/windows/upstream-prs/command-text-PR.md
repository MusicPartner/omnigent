# Upstream proposal: one helper for host command strings

Status: draft for maintainer review. Nothing has been sent upstream. Target: `omnigent-ai/omnigent`, branch `main`
(checked against `origin/main` `2691976ca`, 2026-12-02). Larger changes need an issue first, so this package has
the issue text (part A), the pull request description in the upstream template (part B), the technical
specification (part C), the test plan (part D) and a reproduction (part E).

---

## Part A: issue

**Title:** Command strings embedded in TOML hook and MCP configs break on paths that contain `'`, `"` or `\`

**Type:** Bug

### Observed impact

Omnigent writes several command strings into configuration files that another program parses. Two of these
renderings produce invalid or wrong TOML when a path contains ordinary characters:

1. `omnigent/harnesses/kimi_native/credentials.py`, `render_kimi_hooks_toml`, puts `shlex.quote` output inside a
   TOML basic string (`command = "..."`). The inline comment says `shlex.quote` output "contain[s] no double quotes
   or backslashes". It does: `shlex.quote` renders `'` as `'"'"'`. If the interpreter path or the bridge directory
   contains an apostrophe (for example `/home/dev/John's projects/.venv/bin/python`), the generated `[[hooks]]`
   block is not valid TOML. The two Kimi hooks (policy evaluation and permission requests) are then not installed.
2. `omnigent/harnesses/codex_native/bridge.py`, `codex_mcp_config_overrides`, renders
   `mcp_servers.omnigent.command="{python}"` with no escaping. A `"` in the interpreter path makes the `-c`
   override invalid. A `\` is read as a TOML escape, so the path is silently changed (`\n` becomes a newline).
   The `env` value in the same function uses `json.dumps`, which is also not a TOML encoder: for a character
   outside the Basic Multilingual Plane (for example an emoji in a directory name) it emits a UTF-16 surrogate
   pair (`😀`), which TOML rejects.

### Reproduction (Linux or macOS, no Omnigent install needed)

Part E contains a script that copies the two rendering expressions verbatim from `main` and parses the result
with `tomllib`. Result on `main`:

| Interpreter path | Kimi hooks TOML | Codex `command` override |
| --- | --- | --- |
| `/home/dev/.venv/bin/python` | parses | parses |
| `/home/dev/John's projects/.venv/bin/python` | **TOMLDecodeError** | parses |
| `/home/dev/my "env"/bin/python` | **TOMLDecodeError** | **TOMLDecodeError** |
| `/opt/a\nb/bin/python` (literal backslash) | parses, **wrong path** | parses, **wrong path** |

### Root cause

There is no single place that turns an argv into a command string for a given consumer, or that encodes a
string for TOML. About 20 call sites each pick one of four idioms (`shlex.join`, `" ".join(shlex.quote(...))`,
f-strings with `shlex.quote`, raw interpolation), and the TOML cases use either `shlex.quote` or `json.dumps`,
neither of which is a TOML string encoder.

### Expected

Every command string Omnigent writes for a program on the local host is produced by one tested helper, and every
string embedded in TOML round-trips through a TOML parser unchanged.

---

## Part B: pull request description (upstream template)

**Title:** `fix(native): render host command strings and TOML values through one helper`

## Related issue

Closes #<issue number from part A>

## Summary

ELI5: Omnigent writes command lines into files that other programs read. Each place did its own quoting, and two
of them got it wrong for paths with quotes or backslashes. This adds one small helper that every such place uses,
and fixes the two bugs.

- Adds `omnigent/command_text.py` with `join_command`, `quote_argument`, `split_command` (exactly `shlex.join`,
  `shlex.quote`, `shlex.split` today) and `toml_basic_string` (a TOML 1.0 basic-string encoder).
- Fixes the Kimi hooks TOML and the Codex MCP `-c` overrides, which produced invalid or altered TOML for paths
  containing `'`, `"`, `\` or characters outside the Basic Multilingual Plane.
- Routes the remaining host command-string call sites through the helper. Their output is byte-identical on
  Linux and macOS (covered by a parity test). Each call names its consumer (`"shell"`, `"terminal"` or
  `"popup"`), which documents which program parses the string.

```text
argv ──► join_command(argv, consumer=…) ──► command string ──► sh -c / login shell / tmux display-popup
value ─► toml_basic_string(value) ───────────────────────────► kimi config.toml / codex -c key=value
```

## Test Plan

- `uv run --no-sync pytest tests/test_command_text.py tests/test_kimi_native_credentials.py tests/harnesses/codex_native/test_codex_native_bridge.py`
- New fail-before tests: the Kimi hooks TOML and the Codex overrides with interpreter and bridge paths that
  contain `'`, `"`, `\` and an emoji; each value parses back with `tomllib` to the original string. They fail on
  `main` and pass with this change.
- Parity tests: for a corpus of hostile arguments (empty string, spaces, `'`, `"`, `\`, `$`, backticks, newline,
  leading `-`, non-ASCII), `join_command == shlex.join`, `quote_argument == shlex.quote`, and
  `split_command(join_command(argv)) == argv` for every consumer.
- `toml_basic_string` round-trips through `tomllib` for the same corpus plus U+007F and all C0 controls.
- Full suite, `ruff check`, `ruff format --check`, `pyrefly check`.

## Demo

- [ ] Visual demo attached below
- [x] Non-visual evidence provided below or in Test Plan
- [ ] Not applicable — no behavioral change

Before/after of the reproduction in the issue: the four rows parse and round-trip after the change.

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
- [ ] Not applicable

## Coverage notes

The routing part has no behaviour change on Linux or macOS; the parity tests pin that. The two fixes have
fail-before regression tests.

## Release notes

- [ ] No — no noteworthy user-facing change.
- [x] Yes — include the entry in the Changelog section.

## Changelog

Kimi and Codex native sessions now start correctly when the Python interpreter or bridge path contains quotes,
backslashes or emoji.

---

## Part C: technical specification

### C.1 New module `omnigent/command_text.py`

Verified: `ruff check` and `ruff format --check` with the repository configuration; parity and TOML round-trip checks pass.

```python
"""Render command strings and TOML values that programs on the local host parse.

Commands for remote POSIX sandboxes are parsed by the sandbox's shell, not the host's; build those
with :mod:`shlex` directly.
"""

from __future__ import annotations

import shlex
from collections.abc import Sequence
from typing import Literal, get_args

CommandConsumer = Literal["shell", "terminal", "popup"]
"""Which program parses the string.

``"shell"``: a POSIX shell or hook runner (``sh -c``, agent hook commands, generated scripts).
``"terminal"``: the user's interactive shell (printed commands, terminal pane commands).
``"popup"``: the terminal multiplexer's popup command (``tmux display-popup``).
"""

_CONSUMERS = frozenset(get_args(CommandConsumer))


def _require_consumer(consumer: str) -> None:
    if consumer not in _CONSUMERS:
        raise ValueError(f"unknown command consumer {consumer!r}")


def join_command(argv: Sequence[str], *, consumer: CommandConsumer = "shell") -> str:
    """Return ``argv`` as one command string for ``consumer``.

    :param argv: Program and arguments.
    :param consumer: The program that parses the string.
    :returns: The command string; identical to ``shlex.join(argv)`` on POSIX hosts.
    :raises ValueError: When ``consumer`` is not a known consumer.
    """
    _require_consumer(consumer)
    return shlex.join(argv)


def quote_argument(value: str, *, consumer: CommandConsumer = "shell") -> str:
    """Return ``value`` quoted as one argument for ``consumer``.

    :param value: The argument.
    :param consumer: The program that parses the string.
    :returns: The quoted argument; identical to ``shlex.quote(value)`` on POSIX hosts.
    :raises ValueError: When ``consumer`` is not a known consumer.
    """
    _require_consumer(consumer)
    return shlex.quote(value)


def split_command(command: str, *, consumer: CommandConsumer = "shell") -> list[str]:
    """Split a command string written for ``consumer`` into argv.

    :param command: The command string.
    :param consumer: The program the string was written for.
    :returns: The argv; identical to ``shlex.split(command)`` on POSIX hosts.
    :raises ValueError: When the string has unbalanced quotes or ``consumer`` is unknown.
    """
    _require_consumer(consumer)
    return shlex.split(command)


_TOML_ESCAPES = {
    '"': '\\"',
    "\\": "\\\\",
    "\b": "\\b",
    "\t": "\\t",
    "\n": "\\n",
    "\f": "\\f",
    "\r": "\\r",
}


def toml_basic_string(value: str) -> str:
    """Return ``value`` as a TOML 1.0 basic string, including the surrounding quotes.

    Escapes ``"``, ``\\``, the C0 controls and U+007F. Every other character, including characters
    outside the Basic Multilingual Plane, is written literally; ``json.dumps`` is not a TOML
    encoder because it emits UTF-16 surrogate escapes, which TOML rejects.

    :param value: Any string.
    :returns: A quoted TOML basic string that parses back to ``value``.
    """
    out = []
    for char in value:
        if char in _TOML_ESCAPES:
            out.append(_TOML_ESCAPES[char])
        elif ord(char) < 0x20 or ord(char) == 0x7F:
            out.append(f"\\u{ord(char):04X}")
        else:
            out.append(char)
    return '"' + "".join(out) + '"'
```

Design notes:

- **Behaviour on Linux and macOS is unchanged** for all routed sites: the functions return exactly what the
  replaced `shlex` calls returned. Only the two buggy TOML renderings change output, and only where the old
  output was invalid or wrong.
- **Why a `consumer` argument when all three are identical today.** The three consumers are different parsers
  that happen to agree on POSIX hosts: a hook runner, the user's interactive shell (which may be `fish` or
  `nushell`, whose quoting rules differ from POSIX `sh`), and the multiplexer's popup command. Naming the consumer
  at the call site documents the contract, makes review of new call sites easier, and gives any deployment that
  needs different rules one place to adapt instead of each call site. The argument is keyword-only with a default,
  so it costs nothing at sites that do not care.
- **Why a module at the package root.** Call sites live in `harnesses/`, `native/`, `inner/`, `runtime/`,
  `onboarding/` and `update_check.py`; a root module avoids a dependency from `update_check` or `runtime` on
  `native`.
- **Unknown consumers fail.** `Literal` is not enforced at runtime, so each function validates `consumer` and
  raises `ValueError` for a typo instead of silently accepting it.
- **No new dependency.** Standard library only.

### C.2 Bug fixes

| File (on `main`) | Function | Change |
| --- | --- | --- |
| `omnigent/harnesses/kimi_native/credentials.py` (142-165) | `render_kimi_hooks_toml` | Build each hook command with `join_command([python, "-I", "-m", "omnigent.harnesses.kimi_native.hook", <verb>, "--bridge-dir", str(bridge_dir)])` and emit `command = {toml_basic_string(cmd)}`. Remove the incorrect comment about `shlex.quote` output. |
| `omnigent/harnesses/codex_native/bridge.py` (448, 451) | `codex_mcp_config_overrides` | `mcp_servers.omnigent.command={toml_basic_string(python)}` and the `env.<DATA_DIR_ENV_VAR>` value through `toml_basic_string` instead of `json.dumps`. `args_toml` stays `json.dumps` of an ASCII-only list, or moves to a small TOML array helper built on `toml_basic_string` (preferred, for consistency). |

### C.3 Routed call sites (byte-identical output on POSIX)

| File (on `main`) | Site | Replace | With |
| --- | --- | --- | --- |
| `omnigent/acp_cli_harnesses.py` (87) | `login_command` | `shlex.join([...])` | `join_command([...], consumer="terminal")` |
| `omnigent/onboarding/openclaw_config.py` (35) | `command_line` | `shlex.join([...])` | `join_command([...])` |
| `omnigent/runtime/workflow.py` (1989) | `HARNESS_ACP_COMMAND` | `shlex.join([...])` | `join_command([...])` |
| `omnigent/inner/acp_executor.py` (518) | `AcpExecutor.__init__` | `shlex.split(config.command)` | `split_command(config.command)` |
| `omnigent/inner/pi_executor.py` (2750) | Pi provider `apiKey` | `shlex.quote(str(auth_client))` | `quote_argument(str(auth_client))` |
| `omnigent/native/native_policy_hook.py` (195-198) | `policy_hook_wrapper_script` | `shlex.quote(...)` ×5 | `quote_argument(...)` ×5 |
| `omnigent/harnesses/hermes_native/bridge.py` (455-459) | `inject_relay_into_policy_hook` | `shlex.quote(...)` ×6 | `quote_argument(...)` ×6 |
| `omnigent/native/native_cost_popup.py` (288, 363) | `launch_cost_popup`, `launch_blocked_notice` | `shlex.join(argv)` | `join_command(argv, consumer="popup")` |
| `omnigent/native/_native_resume_hint.py` (37-48) | `format_native_resume_command` | `shlex.split` / `" ".join(shlex.quote(...))` | `split_command(..., consumer="terminal")` / `join_command(..., consumer="terminal")` |
| `omnigent/update_check.py` (1481, 1742) | `_pip_invocation`, `_run_upgrade_command` | `shlex.quote` / `shlex.split` | `quote_argument` / `split_command` |
| `omnigent/harnesses/codex_native/app_server.py` (3471, 3567) | `_codex_policy_hook_command`, `_codex_route_turn_hook` | `shlex.join(...)` | `join_command(...)` |
| `omnigent/inner/codex_executor.py` (1669) | `_codex_router_hook_command` | `shlex.join(argv)` | `join_command(argv)` |
| `omnigent/harnesses/cursor_native/bridge.py` (388) | `build_hooks_config` | `" ".join(shlex.quote(part) ...)` | `join_command([...])` |

### C.4 Out of scope (deliberately unchanged)

- Commands for **remote POSIX sandboxes** (`omnigent/onboarding/sandboxes/kubernetes.py`, `base.py`, `blaxel.py`,
  and similar). They are parsed by a Linux container shell regardless of the host, so they must keep using
  `shlex` directly. A module docstring note in `command_text.py` says so.
- tmux protocol arguments (`send-keys`, `load-buffer` and similar in `claude_native/bridge.py`, `repl/_tmux_pane.py`):
  they are argv lists, not command strings.
- `printf %s <key>` credential commands (`runtime/workflow.py`, `codex_native/app_server.py`): the command shape,
  not only the quoting, is shell-specific; a separate change if wanted.
- No lint rule in this PR. A follow-up can add a custom lint that flags new `shlex.join/quote/split` in the listed
  modules.

### C.5 Compatibility and risk

- No public API change; the new module is internal.
- Output changes only in the two buggy renderings, where the old output was invalid or altered.
- Generated files (`config.toml` for Kimi) are rewritten on the next session start; no migration is needed.

---

## Part D: test plan (files mirror the source layout)

`tests/test_command_text.py` (new):

1. `test_join_quote_split_match_shlex_for_every_consumer`: parametrized over `("shell", "terminal", "popup")` and a
   corpus of hostile arguments; asserts equality with `shlex.join`, `shlex.quote`, `shlex.split`.
2. `test_split_inverts_join`: `split_command(join_command(argv, consumer=c), consumer=c) == argv`.
3. `test_toml_basic_string_round_trips`: for the corpus plus every C0 control, U+007F, `"`, `\`, and an emoji,
   `tomllib.loads("v = " + toml_basic_string(s))["v"] == s`.
4. `test_toml_basic_string_escapes_only_what_toml_requires`: non-ASCII text stays literal.
5. `test_unknown_consumer_is_rejected`: `join_command(["a"], consumer="shel")` raises `ValueError`.

`tests/test_kimi_native_credentials.py` (extend):

6. `test_hooks_toml_survives_quotes_and_backslashes_in_paths` (fail-before): for interpreter and bridge paths with
   `'`, `"`, `\` and an emoji, the rendered text parses with `tomllib`, and `shlex.split(command)` returns the
   original interpreter path and bridge path.

`tests/harnesses/codex_native/test_codex_native_bridge.py` (extend):

7. `test_mcp_overrides_are_valid_toml_for_any_path` (fail-before): every `key=value` override's value parses with
   `tomllib` and equals the original interpreter path or data-dir path.

---

## Part E: reproduction script

Copies the two expressions verbatim from `main`; needs only Python 3.11+. The backslash rows print "parses": the
TOML is valid, but `
` is decoded as a newline, so the stored path differs from the real one. The last line raises by
design, showing that `json.dumps` output is not valid TOML for characters outside the Basic Multilingual Plane.

```python
import json, shlex, tomllib
from pathlib import PurePosixPath

def kimi(python: str, bridge_dir: str) -> str:
    base = f"{shlex.quote(python)} -I -m omnigent.harnesses.kimi_native.hook"
    bridge = shlex.quote(str(PurePosixPath(bridge_dir)))
    pre = f"{base} evaluate-policy --bridge-dir {bridge}"
    return '[[hooks]]\nevent = "PreToolUse"\n' f'command = "{pre}"\n' "timeout = 600\n"

def codex_command(python: str) -> str:
    return f'mcp_servers.omnigent.command="{python}"'

for python in ["/home/dev/.venv/bin/python", "/home/dev/John's projects/.venv/bin/python",
               '/home/dev/my "env"/bin/python', "/opt/a" + chr(92) + "nb/bin/python"]:
    for name, render in (("kimi", lambda p: kimi(p, "/tmp/b")), ("codex", lambda p: "v = " + codex_command(p).split("=", 1)[1])):
        try:
            tomllib.loads(render(python)); print(name, repr(python), "parses")
        except tomllib.TOMLDecodeError as exc:
            print(name, repr(python), "TOMLDecodeError:", exc)
print(tomllib.loads("v = " + json.dumps("/x/\U0001F600")))  # raises: surrogate escapes are not valid TOML
```
