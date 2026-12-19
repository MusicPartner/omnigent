# P89: Copilot SDK, generic ACP and a native CLI option

**Converge in place.** Keep upstream's two executors. Neither needs a fork replacement. The SDK needs a version migration upstream first; ACP already has a vendor boundary. A real Copilot terminal would be a third integration, not a new name for ACP.

Evidence key: U = upstream/main `30ba9c0ab7`, B = `v0.26.0`, F = fork `6fe1776f73` in citations. Python paths start at `omnigent/` unless noted. Counts use B to F. The matrix, targets, PRs and savings are proposals, not observed runtime behavior. All live behavior is unverified.

- Claude Agent SDK executes the CLI selected by `cli_path` (U `inner/claude_sdk_executor.py:1573`). Codex keeps one headless `codex app-server` per session (U `inner/codex_executor.py:1-5`). Their terminal paths are separate (section 3).
- Copilot SDK also drives a CLI headless. U `inner/copilot_executor.py:48-60,764-774` starts the bundled backing CLI via `CopilotClient`. F `inner/copilot_executor.py:755-764` uses `RuntimeConnection.for_spawned_stdio`, **not upstream**. F `pyproject.toml:267-269` selects SDK 2 with a downloaded runtime; the precise CLI version pin is unverified.
- The directly configured CLI runs as `copilot --acp` (F `_fork/harness_startup_copilot.py:20-25`), through the generic protocol driver (U `inner/acp_executor.py:1-12`). Prefer SDK for new automation, ACP for protocol clients, native for interactive work only.

| Concern (one shared owner)                   | SDK: headless                              | Native: interactive, proposed                       | ACP: protocol, optional Copilot agent        |
| -------------------------------------------- | ------------------------------------------ | --------------------------------------------------- | -------------------------------------------- |
| Install and readiness (host)                 | SDK distribution and pinned runtime        | Installed CLI and terminal support                  | Same installed CLI, verify ACP support       |
| Auth and inventory (host account probe)      | Resolve SDK token or login                 | CLI login and user config                           | Same CLI login, never import SDK             |
| Catalog and effort (host picker)             | Account list and inference options         | Mirror CLI selection                                | Advertised config options only               |
| Managed route and privacy (runner)           | Named inference provider                   | Reuse CLI environment only if verified              | CLI environment, restart on model change     |
| Policy and review (server)                   | SDK callbacks, default automation route    | CLI hooks and live approvals, no unattended default | ACP permissions plus CLI gate where required |
| Questions and MCP (adapter/relay)            | Interaction callbacks and tool definitions | CLI MCP config and terminal prompts                 | Session MCP negotiation and question tool    |
| Images (shared content parsing)              | Session attachments                        | Verified terminal attachment mechanism              | Negotiated blocks                            |
| Children and usage (runner accounting)       | Agent events                               | Mirror transcript or event feed                     | Extension events and result usage            |
| Delivery and resume (one driver per session) | SDK session and replay                     | Terminal attach and vendor resume                   | ACP prompt and cold replay                   |

Share CLI launch settings and hook payload translation where versions agree, never process state or hook ownership. Add new headless Copilot features to SDK first; extend ACP only for protocol capabilities or existing agent guarantees. Never run two drivers to fill a missing capability.

## Shared boundaries and accounting

Fork sources for the matrix and inventory:

- Host gates and routes: `_fork/windows_copilot_gateway.py:17-23`, `server/fork_acp_model_options.py:67-105`, `server/fork_acp_policy_host_gate.py:27-76`, `inner/acp_policy_server_setting.py:28-53`, `web/src/hooks/useHosts.ts:705`, `web/src/pages/settings/search/catalog/harnesses.ts:11-18`.

- Route and mode: `project_connections.py:62-75`, `runner/harness_connection.py:77-189`, `_fork/harness_connections.py:61-115`, `_fork/unattended.py:16-62,93-118`, `runner/app.py:3994-3999,7880-7884,9940`.
- Registration: `_fork/patches.py:51-81`, `_fork/copilot_harness_install.py:25-70`, `_fork/harness_startup_copilot.py:78-208`, `server/fork_picker_agents.py:53-54`; repository `docs/windows/PATCHES-BY-MODULE.md:419-422,442-463,744-765,1021`.
- Web under `web/src/`: `hooks/useHarnessInventory.ts:36-47,356`, `pages/settings/SettingsHarnessesSection.tsx:764-904`, `lib/pickerHarnessModels.ts:110-126,175`, `shell/NewChatDialog.tsx:3945-3957,6952,8424`, `shell/useCopilotPermission.ts:1-25`, `lib/sessionCapabilities.ts:43-44`.

Compare `v0.26.0` with integration `6fe1776f73` using `git diff --numstat` and `-U0`; upstream main inspected at `30ba9c0ab7`. Counts are changed lines (additions plus deletions, including comments), not net growth. G = generic upstream contract, F = fork policy, D = duplicate. New leaves cost **0 upstream lines**, not zero maintenance. Mixed files below give whole-file context, not savings. Exclude tests, lock churn and unrelated platform work.

- F: `project_connections` and `runner/harness_connection` select the project route at session init and clear it on close. Keep keys runner-local. `harness_connections` hands off only to the selected transport. Never substitute personal credentials for a failed managed route.
- F: `unattended.review_labels` reserves server labels; `copilot_env` passes explicit manual/assisted modes at both runner starts (10 changed lines in `runner/app.py`). Preserve raw identity before canonicalization. Automatic review rejects policy ASK with feedback, without deferred writes or a session interrupt. Never translate it to bypass.
- G: host model options, install specs and readiness describe capabilities. F: `picker_agents`, `fork_picker_agents`, `copilot_harness_install`, `harness_startup_copilot`, `copilot_account_probe` and `copilot_inventory` supply rows, redacted startup, sign-in, provider summaries and opt-in user MCP/skills/plugins. Shared inventory is not evidence of a running relay or a usable SDK.
- Web (mixed): `useHarnessInventory` 92, `HarnessCatalog` 99, `SettingsHarnessesSection` 449, search `catalog/harnesses` 196, `NewChatDialog` 75. Keep generic rendering and host selection; F leaves `forkHarnessRows`, `ForkHarnessDetails`, `forkCopilotAccount`, `pickerHarnessModels` and `useCopilotPermission` supply identity, project precedence and capability-gated controls. Never merge session IDs, readiness or model caches by account family.
- Register temporary adapters in `_fork/patches.py`; check fingerprints with `tests/test_fork_patch_guards.py` and refresh `docs/windows/PATCHES-BY-MODULE.md`. Delete a wrapper when its contract lands. Never copy a turn loop to reduce the line count.

**Gate every step.** First capture current behavior (0 lines). Keep each change independently revertible, with old wire readers until mixed-version tests pass. Run focused fake SDK/stdio tests, patch guards and picker tests; require the orchestrator's six-harness live checks before proceeding: launch, two turns, tool approval/refusal, stop, resume and usage. Also run a non-Copilot ACP control. Revert the step on regression, never disable policy. Savings below count original hunks retired only after equivalent upstream adoption, not work merely submitted.

## 1. Copilot SDK (`copilot`)

### Inventory

`inner/copilot_harness.py` still builds the executor; its 4+/4- are documentation. `inner/copilot_executor.py` is 214+/109-. Partition by new-side hunk start so shared imports and option dictionaries count once:

| Executor lines   | Changed | Owner and contract                                                                                                          |
| ---------------- | ------: | --------------------------------------------------------------------------------------------------------------------------- |
| 1-353            |      54 | G SDK 2 API, imports, types and callback declarations                                                                       |
| 354-455, 902-947 |      22 | G latest user message, attachment protocol and send                                                                         |
| 456-708          |      91 | G lifecycle, permission and interaction handlers; F managed model/provider fields (5) and mode input (1)                    |
| 709-740          |      23 | G client import and host handling; F PowerShell/privacy in spawn environment (13-line replacement)                          |
| 741-853          |      77 | G runtime start, close races, tool definitions, streaming, interaction, inference, BYOK create/resume; F provider selection |
| 854-901          |      22 | F managed model precedence (11); G reset and failed-session disposal (11)                                                   |
| 948-1071         |      10 | G child event demultiplexing                                                                                                |
| 1072-end         |      24 | G stop/refusal diagnostics, close state and host/token documentation                                                        |

- G setup: `pyproject.toml` extra 8, `onboarding/copilot_auth.py` 59, `cli_config.py` 53 (includes login), `onboarding/harness_install.py` comment 7. Detect overlapping distributions, provision runtime separately. F web install, Windows credential store, gateway refusal and login hint via `windows_misc`, `windows_copilot_gateway`, `fork_copilot_install`.
- G leaves: `inner/copilot_models` host catalog, `copilot_tool_hook` native pre-call policy, `_fork/copilot_sdk` SDK 2 mapping, images, questions/forms and child accounting, `copilot_children` correlation, `copilot_approval` request-scoped rejection. Runner child completion adds 4 changed lines including import. F: `credentials_fail_closed`, `windows_copilot_policy`, `outbound_privacy`, managed selection in `inner/copilot_provider`.
- D only after port: main `617ab1b0e9` provides compatible endpoints via `CopilotProviderConfig`, provider selection, token refresh and resume, **still SDK 1**. It does not implement SDK 2 named inference models, per-project selection or CLI environment routing. No wholesale revert or parallel SDK installs.

Source anchors for the inventory and target:

- U `pyproject.toml:275`, `inner/copilot_harness.py:165-216`, `inner/copilot_executor.py:162-191,590,791-841,999,1351` (SDK 1, builder, tools, provider refresh and usage). F `inner/copilot_harness.py:10,27,152-155` and executor ranges above.
- F `onboarding/copilot_auth.py:130-174,192-230`, `cli_config.py:2999-3160,4026-4034,4512-4535`, `onboarding/harness_install.py:177-178`, `_fork/windows_misc.py:178-205,248-260`, `_fork/credentials_fail_closed.py:40-41,91`, `_fork/outbound_privacy.py:187-205`.
- F `inner/copilot_models.py:1-6,90-125,149-193`, `inner/copilot_provider.py:146-166,208-226`, `_fork/copilot_sdk.py:37-115` (catalog, provider and images); U `util/reasoning_effort.py:34-37` (SDK ladder).
- F `inner/copilot_tool_hook.py:28-45,67-115`, `_fork/copilot_sdk.py:121-253,254-305`, `_fork/copilot_children.py:12-51`, `runner/app.py:8736-8741`; repository `docs/windows/PATCHES-BY-MODULE.md:577-585,972-973` (call decisions, forms and completion).

### Target

1. Keep upstream `copilot_harness._build_copilot_executor`, `CopilotExecutor`, adapter and session cache. Setup, probe and run must agree on SDK 2 (`microsoft-copilot-sdk`), runtime availability, explicit token/host, then eligible CLI login before `gh`. Fail closed on unreadable configured credentials. Reject unsupported Windows gateway routes, not ordinary GitHub sessions.
2. Use `HostProcess._handle_model_options` with a short-lived SDK `list_models` client, account/version-scoped catalog and upstream `COPILOT_EFFORTS` intersected with model support. Project models override personal listings. Map the chosen provider at construction, not through mutable executor fields. Separate GitHub, gateway and compatible routes; disable GitHub inference for BYOK, retain wire ID, limits, vision and effort on refresh. No project secrets in settings or logs.
3. SDK `on_pre_tool_use` covers auto-approved built-ins. Correlate with `permissions.on_request` by call ID, evaluate once, respect managed approval and deny without a required reviewer. Keep manual/assisted SDK mode distinct from server ASK handling. Refuse one call, not siblings. Use interaction callbacks for questions and forms, not approval prompts.
4. Keep upstream in-process tool definitions and server call/result checks for bridged tools. Don't double-check them in the native hook. A pre-hook alone cannot suppress native results: require a proven blocking result callback before claiming both checkpoints. Keep image-only turns, all user images on cold replay and latest only when warm.
5. Route agent-scoped events to the spawning call, not parent text or counters. Use adapter completion and runner child reporting once per child; retain upstream parent usage/cost conversion. Preserve interrupt during startup, failed-client cleanup and cold transcript rebuild.

### Migration and upstream PRs

- S1 (0): pin GitHub, gateway and managed fixtures, including credential failure, refresh, model switch and Windows privacy. Wait for the release containing the whole provider change; do not transplant SDK 1 call sites.
- S2 (up to 135): upstream SDK 2 packaging, onboarding, host login and runtime readiness with the matching client API port. Switch dependency and client atomically. Keep the fork's working SDK 2 until then. Count setup and harness docs here, executor below.
- S3 (about 150): upstream client lifecycle and inference plus an explicit provider input and spawn environment seam. Bind F at the builder, drop `_provider_for`/`_model_for` mutation. Test stop during startup and refreshed BYOK. Budget: 54 + 23 + 77 + 22 + 24 less callback work retained for S4.
- S4 (remaining executor, about 173; runner 4): separate upstream PRs for policy/elicitation, attachments, then child completion. Replace each bridge only after concurrent denial, image replay and child totals match. Upstream host catalog separately (0 inline); keep account UI local. Recount against the new base rather than promising all 323 lines disappear.

## 2. Generic ACP (`acp`, `acp:<slug>` and built-in rows)

### Inventory

`inner/acp_harness.py`, `acp_cli_harnesses.py` and `inner/acp_extension.py` have **0** fork edits. `inner/acp_executor.py` is 41+/16-. Source anchors:

- U `acp_cli_harnesses.py:23-25,92`, B `onboarding/acp_auth.py:45,192-217`, U `inner/acp_harness.py:123-177`, `inner/acp_extension.py:49-75` (built-in vs configured identity and extension boundary).
- U `inner/acp_executor.py:984,1049,1328,1402,1541,1569-1584,1733,1961,2002,2082` (relay, policy decoding, images, usage, correlation and model). F `inner/acp_executor.py:175,331-337,1569-1584,1653-1655,1734-1742,1775,1969-2000,2050-2132` (table below).
- F `onboarding/acp_auth.py:36,65-66,187-190,254-256,278-282`, `runtime/workflow.py:59,2071`, `harness_plugins.py:941-945`, `_fork/windows_misc.py:266-277`, `inner/acp_models.py:94-181`, `host/harness_startup.py:23-28,66`, `server/routes/harness_startup.py:25-31,50-58`.
- F `runtime/harnesses/_executor_adapter.py:65-72,309`, `inner/acp_question_tool.py:130-192`, `_fork/acp_copilot_policy.py:17-115`, `inner/acp_copilot_policy_hook.py:1-29,101-115`, `inner/acp_assisted.py:17-37,78-100,117-173`, `_fork/copilot_acp_effort.py:35-115`, `inner/copilot_provider.py:229-304`; repository `docs/windows/PATCHES-BY-MODULE.md:515-530,1035`.

| Changed | Owner and contract                                                                      |
| ------: | --------------------------------------------------------------------------------------- |
|       4 | D bridge call correlation via update name, already on main `d7052e99ea`                 |
|      26 | G terminal call bookkeeping, stale state reset, bounded longer idle wait for open tools |
|      23 | G `_turn_options` after model selection, config preference and error before prompt      |
|       4 | F Windows text attachment decoding, not image transport                                 |

- `onboarding/acp_auth.py` 19: F Copilot mention default and saved opt-out 14, platform command split 5. `runtime/workflow.py` 3: platform join. `harness_plugins.py` install hunk 6: F npm update eligibility. `windows_misc` wraps parsing and `windows_acp_policy` normalizes shell/patch inputs.
- G host discovery: `inner/acp_models`, `server/fork_acp_model_options`, startup host 9 and route 26 (`harness_startup.py`), `useHosts` 5. F redaction and Copilot defaults. D separate slug validation/routes once upstream preserves IDs. G relay question support (`acp_question`, `acp_question_tool`, shared `_executor_adapter.py` 11).
- F Copilot only: `acp_copilot_file_mentions`, `acp_copilot_policy`, `inner/acp_copilot_policy_hook`, `acp_assisted` and its hook, `acp_policy_server_setting`, `fork_acp_policy_host_gate`, CLI half of `copilot_provider`, `copilot_acp_effort` and `sessionCapabilities.ts` 1. No generic ACP permission or effort default follows from these.

### Target

1. Follow the guide: use `ACP_CLI_HARNESSES` for fixed vendor-owned CLIs (no model overrides), `AcpAgentEntry` and host `resolve_acp_agent` for configured commands. Keep `acp:copilot-cli` configured and distinct; adding a second fixed row loses model control. Preserve host-only slugs and shadowing. CLI owns login, binary readiness and install hints; never require the SDK.
2. Keep `acp_harness.create_app` and `AcpExecutor` responsible for stdio, initialize, session/new, permission options, prompt, cancel, reset and close. Probe advertised models/config options without relay or prompt, keyed by server, host and slug. Respect send-model settings. No catalog means no invented choices. Show session MCP names separately from installed servers; hide configured arguments.
3. Keep negotiated image blocks and text fallback, `_usage_with_active_model` only when reported, and `AcpExtension.subagent_sources` for real vendor signals. No synthetic child usage. Expose questions only with a live Omnigent MCP relay and card handler. Keep bridged call/result checks; standard ACP permission requests do not cover every native call or gate results.
4. Compose Copilot behavior once at `_build_acp_executor` after resolving the command (`is_copilot_command`); require matching session identity for managed settings. Other agents keep their existing extension or `NO_ACP_EXTENSION`. Today the extension supplies only subagent sources. Propose neutral per-session configuration and lifecycle callbacks, not a new registry. Until accepted, scope existing guarded wrappers to that agent.
5. Only this CLI gets privacy overrides, mention defaults, `COPILOT_PROVIDER_*` and model-dependent effort. Strip handoff variables from child environments. A managed model change requires process restart, fresh relay and cold replay. Otherwise switch model before setting advertised effort, restore per-model defaults on clear and forget options on reset. Reject unsupported selections before prompting.
6. Preserve server `acp_policy.all_tools`, old-host capability gate and hook integrity checks. When enabled, force permission requests even for reads. Assisted requires CLI >=1.0.105 and the direct pre-tool gate: ALLOW leaves vendor review intact, DENY blocks, residual requests reject once. Reject conflicting launch flags and missing required hooks; close the gate on failure. Never install this behavior for another agent.

### Migration and upstream PRs

- A1 (4): take the release containing `d7052e99ea` or the whole commit with `-x`; include main's separate argument decoding fix `a63b7913f6` through normal integration. Verify tool correlation and policy input. No second correlation PR.
- A2 (26 then 23): upstream open-tool timeout/reset independently of a neutral post-model option callback. Test completed-first updates, silent agents and conflicting catalogs. Move effort to the callback; keep CLI policy wrappers until extension tests cover launch, requests, teardown and two simultaneous agents (0).
- A3 (up to 40 then 11): upstream host slug routing/startup and model discovery, then relay question capability. Remove duplicate route only after old-host fallback tests. Preserve redaction. Move mention defaults to a scoped onboarding seam (14); keep explicit false. Platform decoding/split/join (12) stay until equivalent shared helpers land.
- Shared UI last (0 assumed): remove redundant picker paths only after host-only agents, missing binaries, account switches and project models agree across settings and launch. Do not rewrite shared settings, native recovery or unrelated agents to claim savings.

## 3. Native Copilot CLI: relevant only for terminal parity

**Add, do not substitute.** No `copilot*` directory appears in `git ls-tree -d --name-only 30ba9c0ab7:omnigent/harnesses` (absence has no line number). The generic ACP driver is not a terminal bridge (U `inner/acp_executor.py:1-12`). Treat shared terminal input, local command mirroring and native Copilot hooks as **unverified**, not as ACP guarantees. Keep SDK automation and existing ACP sessions, IDs, hooks and saved defaults intact.

- Claude: U `inner/claude_native_executor.py:1` bridges web turns into Claude Code. Under `harnesses/claude_native/`, `main.py:1-6` binds the terminal, `bridge.py:21-25` sends tmux keys, `hook.py:1` records hooks and `forwarder.py:1` forwards the transcript.
- Codex: U `inner/codex_native_executor.py:1` targets a native TUI thread. Under `harnesses/codex_native/`, `main.py:1` wraps the TUI, `bridge.py:186-192` tracks the app-server socket, `hook.py:1` handles policy and `forwarder.py:1` forwards app-server notifications.
- N1 after S4 and A3 (0): prove the real interactive `copilot` **without ACP** exposes stable session/turn IDs, bidirectional delivery, interrupt, resume and structured events or a replayable transcript. Prefer a supported control API; otherwise require acknowledged terminal input and a durable cursor. Existing ACP hooks do not prove native coverage. Stop if delivery, deduplication or blocking policy cannot be verified.
- N2 (new package, 0 executor savings): only on success propose upstream `harnesses/copilot_native` and native registration behind a default-off gate. Reuse terminal ownership, Windows transport, MCP relay, login and privacy leaves. Verify attach/reconnect, simultaneous local/web input, approval and result suppression, cancel, model changes, usage and cleanup before opt-in. Advertise images, children and session commands only with evidence. No automatic ACP migration.
