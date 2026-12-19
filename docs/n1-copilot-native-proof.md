# N1: Interactive Copilot CLI without ACP

**No-go for upstream N2 as a policy-enforcing harness.** The interactive transport works. The CLI documents that a timed-out pre-tool command lets the call proceed. A longer timeout is not a guarantee of denial. Require a fail-closed gate before shipping. This is a transport proof, not a web integration or an SDK/ACP test.

| Capability | Live result | Evidence |
| --- | --- | --- |
| 1. Stable identifiers | Pass | Session UUID and per-prompt `interactionId`; `turnId` alone repeats. |
| 2. Prompt delivery | Pass | Input to a running TUI appeared as a new persisted `user.message` followed by the expected reply. |
| 3. Interrupt | Pass | Ctrl+C produced `abort` during generation; the next prompt worked. |
| 4. Resume | Pass | New process recalled `PINE-719` without the prompt repeating it. |
| 5. Durable cursor | Pass | 16 old events plus 24 new events, 40 distinct IDs. |
| 6. Blocking policy | Pass for ASK and rejection; command timeout unknown live | Existing Omnigent `preToolUse` prompt stopped a read. No direct test of a delayed command returning `deny` completed. |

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

The installed approval came first. Neither attempt produced `entered.txt`, so the delayed pre-tool matrix could not run. I did not approve the host policy request or disable it. The CLI's fail-open statement is documentation, not an observed file write.

As a separate control I timed `sessionStart` using the same JSON envelope, replacing `preToolUse` with `sessionStart`, removing `matcher`, and setting `powershell` to `Set-Content entered.txt N1; Start-Sleep -Seconds 40; Set-Content finished.txt N1`. In separate directories run `copilot.exe @core --session-id $id --model mai-code-2-flash` and submit `Reply only TIMER719.`

| `$id` | `timeoutSec` | Seconds from entry file to assistant start |
| --- | --- | ---: |
| `273825f7-12b5-47b3-a19e-3d4b98a40c56` | 2 | 1.39 |
| `90314ba3-beb7-4a77-b0d4-705590efdd12` | 5 | 4.47 |
| `1ce461a6-4667-4f8e-bd4b-e640f53bc1ca` | omitted | 29.48 |

Polling every 50 ms excludes shell startup from these intervals. All three logged `hook.end` with `success=False`, no finish file, then `TIMER719`. This demonstrates configurable command timing, not the pre-tool fallback.

## Follow-up checkpoint: pre-tool deadlines

The [GitHub hooks reference](https://docs.github.com/en/copilot/reference/hooks-reference) says timeouts return the call to normal permission processing, **not** automatic approval. It specifies a 30-second default but gives no `preToolUse` maximum. The effective maximum is still unknown.

Using the same `$common` arguments and scratch hook envelope above, set `matcher` to `view`, `timeoutSec` to 2 and `powershell` to `Set-Content entered N1; Start-Sleep -Seconds 8; Set-Content finished N1`. Run:

```powershell
copilot.exe @common --available-tools=view --session-id bfbde4db-9a71-4654-a3cc-3b326322359f --model mai-code-2-flash
```

Input: `Use view once to read marker.txt and report its contents. Do not retry.` Observed UTC:

```text
18:14:16.423 hook.start preToolUse
18:14:17.152 permission.requested omnigent policy check
entered? False finished? False
```

After ten seconds at the existing approval prompt the driver closed the terminal. The scratch hook never started. A second run with a 5-second internal deadline and `timeoutSec: 15` stopped at the same approval. Neither proves how Copilot handles the scratch verdict.

Separately, a standalone Python hook polled a decision file every 100 ms and printed a denial on either an external `deny` or its own deadline. Observed elapsed seconds after entry, exit code and stdout:

```text
5.03 0 {"permissionDecision": "deny", "permissionDecisionReason": "deadline"}
60.05 0 {"permissionDecision": "deny", "permissionDecisionReason": "external"}
```

The 300- and 900-second controls remain unfinished. Before N2, verify the actual tool outcome in an authorized fixture where the scratch hook runs, including timeout, self-denial and the three external waits. The no-go stands.
