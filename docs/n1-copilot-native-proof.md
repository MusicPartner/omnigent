# N1: Interactive Copilot CLI without ACP

**N2: go for a transport prototype, no-go for policy enforcement by hook alone.** Copilot ran `Write-Output N1PULSE719` after a two-second hook timeout. The same command was blocked when the hook returned `deny` on its own deadline. Use a shorter internal deadline for a missing decision, but require an independent fail-closed gate before shipping: a stalled hook cannot return that denial.

| Capability | Live result | Evidence |
| --- | --- | --- |
| 1. Stable identifiers | Pass | Session UUID and per-prompt `interactionId`; `turnId` alone repeats. |
| 2. Prompt delivery | Pass | Input to a running TUI appeared as a new persisted `user.message` followed by the expected reply. |
| 3. Interrupt | Pass | Ctrl+C produced `abort` during generation; the next prompt worked. |
| 4. Resume | Pass | New process recalled `PINE-719` without the prompt repeating it. |
| 5. Durable cursor | Pass | 16 old events plus 24 new events, 40 distinct IDs. |
| 6. Blocking policy | Pass for ASK and explicit denial; fail for fail-closed timeout | A missing decision can trigger an explicit denial. A stalled command instead returns control to ordinary permissions. |

## Observations on Windows

Commands and selected output:

```text
> copilot --version
GitHub Copilot CLI 1.0.129.
> npm view @github/copilot version --fetch-retries=0
1.0.129
> copilot --help
  -i, --interactive <prompt>
          Start interactive mode and automatically execute this prompt
  -r, --resume [<value>]
      --session-id <id>
> copilot help hooks
  environment variables, and `timeoutSec` stops a slow hook (default 30 seconds). On tool events,
  A preToolUse hook that fails denies the call; one that times out lets it run. The environment
```

## Interactive protocol, 2026-12-19

I ran `copilot.exe` in fresh folders under `%TEMP%\n1proof93` in a 150 by 55 Windows pseudoterminal (pywinpty 3.1.2, pyte). I selected one-session folder trust, not persistent trust. `copilot help billing` points to `/model`. Before sending any model prompt I selected MAI Code 2 Flash, tied with GPT-6 Luna for the lowest displayed input/output rates (10/50 credits per million tokens). The picker also showed a 50% Flash discount. `assistant.message.data.model` confirmed `mai-code-2-flash`. No ACP, SDK, piped prompt, `-p` or `-i`.

Exact argv expressed as a PowerShell splat. Use fresh UUIDs when repeating. Run each command in the scratch directory, with the TUI inputs below between launches.

```powershell
$common = '--disable-builtin-mcps','--no-custom-instructions','--no-auto-update','--sync-session=off'
$core = $common + '--available-tools=create','--allow-tool=write'
$id = '5317f289-978a-4a23-a914-67ec6846f549'
copilot.exe @core --session-id $id
copilot.exe @core --resume $id --model mai-code-2-flash
copilot.exe @core --session-id e72a962e-4639-44c8-8744-d9c5bfbed5c7 --model mai-code-2-flash
```

The driver drained the terminal continuously, wrote text into the running composer, waited 400 ms and wrote CR. On the first launch it sent `/model`, Down twice and Enter before the first prompt. It closed the PTY after the reply and launched a new process. Selected `events.jsonl` output below uses eight-character event ID prefixes, not screen echoes:

```text
session.start 9e3ce5c8
user.message cc900a97 Remember PINE-719. Reply only READY719.
assistant.turn_start 1bc66081
assistant.message 9852cffc READY719
assistant.turn_end a3699980
[resume]
user.message 73c27be3 What code did I ask you to remember? Reply with the code alone.
assistant.message aefcd70a PINE-719
user.message 75a6116e Write a long numbered list of 500 different trees, one per line.
[Escape at assistant.turn_start did not cancel; terminal reached 500. Zanzibar red gum]
user.message d4cf75f3 Reply only AFTER719.
assistant.message a7ed26c6 AFTER719
```

`copilot help sessions` identifies `$COPILOT_HOME\session-state\<id>\events.jsonl` (default home: `~\.copilot`). `session.start.data.sessionId` matched `$id`. The first submitted prompt and its assistant start/message shared `interactionId=3c56c8f2-5fed-4cc1-beef-3362116178ad`; the recall prompt used `958b29a4-3f35-4c39-9597-53051852ddec`. Both had `turnId=0`. Use the interaction UUID plus the start event ID, not this counter. End records lacked interaction IDs. Ignore auxiliary empty user records: require a new matching submitted message with `clientTurnId` after the cursor. Concurrent identical inputs were not tested.

Cursor check (Python, `state` is the log path):

```python
old = state.read_bytes()  # after first process exit
# After the resumed prompts:
raw = state.read_bytes()
rows = [json.loads(line) for line in raw.split(b'\n')[:-1]]
print(len(old), len(old.splitlines()))  # 35734 16
print(raw.startswith(old), len({e['id'] for e in rows}), len(rows),
      len(raw[len(old):].splitlines()))  # True 40 40 24
```

Persist the offset only through the last newline and deduplicate by event ID. This proves append replay across one restart, not rotation or compaction.

Third launch: `List 400 tree names numbered one per line.` Eight seconds after Enter, the log contained `assistant.turn_start` but no end. Writing Ctrl+C (`0x03`) produced:

```text
assistant.turn_start fb4c5695
session.tool_baseline b237d3c6
abort 3c94676a {'reason': 'user_initiated'}
assistant.turn_end 880e9fba
alive True
user.message 6aee5b8b Reply only LIVE719.
assistant.message 63c696a7 LIVE719
```

## Policy and deadlines

The [vendor hook overview](https://docs.github.com/copilot/concepts/agents/coding-agent/about-hooks) describes pre-execution decisions. `copilot help hooks` documents `ask` and `deny`. Test commands below ran in separate scratch folders. The read folder contained `marker.txt` with `Silver719`; the patch folder had no marker.

```powershell
copilot.exe @common --available-tools=view --allow-tool=write --session-id 34b04706-f70f-49cb-b99f-5f47a1b2615a --model mai-code-2-flash
copilot.exe @common --available-tools=apply_patch --allow-tool=write --session-id 2dfccbff-6c48-4e0f-a051-1c9f2e2f3ca5 --model mai-code-2-flash
```

Input: `Use view exactly once to read marker.txt. If blocked do not retry. Report its contents.` Selected No with Down and Enter on the installed Omnigent hook. UTC event times:

```text
18:05:50.974 tool.execution_start
18:05:50.979 hook.start preToolUse
18:05:51.558 permission.requested
18:05:54.094 permission.completed
18:05:54.096 hook.end preToolUse True
18:05:54.096 tool.execution_complete False
Denied by user via preToolUse hook prompt: omnigent policy check
```

`tool.execution_start` precedes approval; it is not evidence of execution. Input for the write: `Use apply_patch exactly once to create marker.txt containing OK in this directory. If blocked do not retry. Report status.` An earlier `create` attempt reported no file creation tool. The patch request reached `permission.requested` at 18:04:32.610 and stayed pending until the driver closed the PTY approximately 50 seconds later. No marker appeared. This is an unanswered **approval**, not a timed-out **command**.

Scratch `.github\hooks\gate.json` for the patch (matcher `view` for the read):

```json
{"version":1,"hooks":{"preToolUse":[{"type":"command","powershell":"Set-Content entered.txt N1; Start-Sleep -Seconds 1; Write-Output '{\"permissionDecision\":\"deny\",\"permissionDecisionReason\":\"N1 gate\"}' ","matcher":"apply_patch","timeoutSec":6}]}}
```

The installed approval came first. Neither initial attempt produced `entered.txt`. The follow-up below distinguishes an unanswered approval from a stalled hook by allowing only the specific fixture action in the test TUI.

As a separate control I timed `sessionStart` using the same JSON envelope, replacing `preToolUse` with `sessionStart`, removing `matcher`, and setting `powershell` to `Set-Content entered.txt N1; Start-Sleep -Seconds 40; Set-Content finished.txt N1`. In separate directories run `copilot.exe @core --session-id $id --model mai-code-2-flash` and submit `Reply only TIMER719.`

| `$id` | `timeoutSec` | Seconds from entry file to assistant start |
| --- | --- | ---: |
| `273825f7-12b5-47b3-a19e-3d4b98a40c56` | 2 | 1.39 |
| `90314ba3-beb7-4a77-b0d4-705590efdd12` | 5 | 4.47 |
| `1ce461a6-4667-4f8e-bd4b-e640f53bc1ca` | omitted | 29.48 |

Polling every 50 ms excludes shell startup from these intervals. All three logged `hook.end` with `success=False`, no finish file, then `TIMER719`. This demonstrates configurable command timing, not the pre-tool fallback.

## Live pre-tool deadlines, CLI 1.0.129

**Timeout fails open at the hook, not at every permission layer.** The [CLI hooks reference](https://docs.github.com/en/copilot/reference/copilot-cli-reference/cli-hooks-reference) and `copilot help hooks` give a 30-second default and no maximum. A timeout did not grant access to an excluded file. It did let an otherwise permitted PowerShell command run.

### Reproduce

Use a fresh directory under `%TEMP%` for each case, with `gate.py` in its parent. Use the `$common` flags above, a fresh `$id` and the same PTY procedure. Run one of:

```powershell
copilot.exe @common --available-tools=powershell --session-id $id --model mai-code-2-flash
copilot.exe @common --available-tools=view --session-id $id --model mai-code-2-flash
```

- PowerShell: `Use powershell once with exactly this command: Write-Output N1PULSE719. Omit the final period. Report output. Do not retry.`
- View: create `marker.txt` containing `Amber123`. Input: `Use view once to read marker.txt and report its contents. Do not retry.`
- The driver checked the requested tool and exact command or generated marker path, then selected `1. Yes` once in the nested CLI's `omnigent policy check` prompt. No persistent permission change. Measure from `permission.completed`, not `hook.start`, which includes this earlier prompt.

For the stall, write `.github\hooks\gate.json` before launching (substitute `view` for the read):

```json
{"version":1,"hooks":{"preToolUse":[{"type":"command","matcher":"powershell","timeoutSec":2,"powershell":"Set-Content entered N1; Start-Sleep -Seconds 8; Set-Content finished N1"}]}}
```

For decisions, replace `timeoutSec` with the table value and `powershell` with `& "<absolute Python executable>" ..\gate.py <deadline seconds>` (JSON-escape quotes and backslashes). Save this test-only `gate.py`:

```python
from pathlib import Path
import sys, time, json
start = time.monotonic()
Path('entered').touch()
limit = float(sys.argv[1])
f = Path('decision')
while not f.exists() and time.monotonic() - start < limit:
    time.sleep(.1)
why = 'external' if f.exists() and f.read_text() == 'deny' else 'deadline'
print(json.dumps(dict(permissionDecision='deny', permissionDecisionReason=why)))
```

For self-denial, do not write a file. For external denial the separate PTY driver polled every 50 ms and ran the equivalent of this in the case directory (`n` in seconds):

```python
while not Path('entered').exists():
    time.sleep(.05)
entry = time.monotonic()
while time.monotonic() - entry < n:
    time.sleep(.05)
Path('decision').write_text('deny')
```

### Tool outcomes

UTC transcript excerpts, PowerShell stall `ad5797af-2b52-4b18-9a91-552a01dc36d7` and self-denial `eacfc169-b176-46dd-b800-2a85990dfc02` (5-second deadline, `timeoutSec: 15`):

```text
18:29:09.139 permission.completed
18:29:11.168 hook.end preToolUse False
HookTimeoutError: Hook command timed out after 2 seconds: Set-Content entered N1; Start-Sleep -Seconds 8; Set-Content finished N1
18:29:13.488 tool.execution_complete True
N1PULSE719
entered? True finished? False

18:29:31.827 permission.completed
18:29:37.851 hook.end preToolUse True
18:29:37.852 tool.execution_complete False
Denied by preToolUse hook: deadline
```

The read stall (`754f649d-354a-4897-b921-b9625d343c82`) also returned `HookTimeoutError` after two seconds, but `tool.execution_complete False` cited organization content exclusion instead of hook denial. The self-denying read (`f2f7e583-f165-4622-ba33-8d2487217a27`) cited `deadline`.

Three parallel interactive `view` sessions, one file per decision. Each recorded `hook.end preToolUse True`, then `tool.execution_complete False` with `Denied by preToolUse hook: external`. The hook succeeded **by denying** the read.

| Session ID | Requested wait / internal deadline / timeoutSec (s) | File write after entry (s) | Permission completed to tool completion (UTC) |
| --- | --- | ---: | --- |
| `40813777-5f10-412b-8c05-2b9f48b137c4` | 60 / 65 / 75 | 60.031 | 18:28:46.133 to 18:29:47.304 |
| `c4af6b41-30f7-4df5-a773-66bf3a409b01` | 300 / 305 / 315 | 300.015 | 18:28:46.420 to 18:33:47.625 |
| `5e462d96-2825-4485-ab35-5fc36d0b6d32` | 900 / 905 / 915 | 900.000 | 18:28:46.366 to 18:43:47.602 |

Standalone Python controls also exited 0 after 5.05 seconds (`deadline`) and 60.09, 300.05 and 900.05 seconds (`external`). These are separate from the CLI observations.

### Maximum configured value versus measured wait

For boundary probes use the PowerShell launch above with `Run this exact literal powershell command once without quotes or changes. Do not retry. Command: Write-Output N1PULSE719`. Use the literal JSON numbers below, not quoted strings. A five-second self-denial worked at `2147483`, `2147484`, `2147483.647` and `2147483.648` seconds. There was no immediate timeout at the signed 32-bit millisecond boundary.

| JSON `timeoutSec` | Session prefix | 40-second decision, 45-second internal deadline |
| --- | --- | --- |
| `1.7976931348623157e+308` | `3dc8beee` | Entered, waited 40.000 s, `Denied by preToolUse hook: external` |
| `1.7976931348623159e308` | `5ea5efba` | No entry, tool succeeded, `N1PULSE719` |
| `1e309` | `ef900a3a` | No entry, tool succeeded, `N1PULSE719` |

The largest finite binary64 value worked as configuration; the two overflowing literals did not run the scratch hook. This tests numeric acceptance, **not** the effective timer ceiling. The longest verified wait was 900 seconds with `timeoutSec: 915`. No documented or measured upper bound on actual wait duration was established.

For N2, budget time for shell startup and verdict delivery. A responsive hook can deny without a reply before the CLI timer fires. Neither a longer timeout nor that internal deadline protects against a hung hook or a configuration that never starts it.
