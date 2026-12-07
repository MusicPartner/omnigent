# Project cost attribution: plan

Status: drafted 2026-12-07, revised the same day after the maintainer's answers. Not started. Tracked
as W-194 in `OPEN-WORK.md`. Generic by design, so every phase is an upstream candidate; nothing here
is Windows-specific.

## Goal

Pick a project for a session, and Omnigent makes sure the agent uses that project's keys and models,
so the spend lands on the project. Two ways to supply the keys must work:

- **Harness BYOM already configured on the host.** Each harness already has per-project BYOK/BYOM
  setups (gateway URL, key, models). The project only says which one to use.
- **An external LLM manager uses the Omnigent API.** It creates projects and their keys and models
  through the API. At session start Omnigent applies them to whichever harness runs the session.

Accounting stays where it is today: the gateway issues one virtual key per project and records spend
against it. All gateways run their latest versions.

## How it is done today, outside Omnigent

An IDE-side gateway connection manager stores connection profiles (gateway URL, one virtual key per
project, models) and activates one per new chat in GitHub Copilot. Requests carry only the project's
key; the gateway does the accounting and the manager reads usage back. Claude Code, Codex and Copilot
CLI are not covered, and the manager has no API to manage profiles in other tools.

## What Omnigent already has

- **Projects** (`SqlProject`, `/v1/projects`, `conversation_metadata.project_id`, New Chat dialog,
  `session create --project-id`). They organise sessions; `config` holds launch hints, not enforced.
- **Host providers**: the `providers:` config (kinds `key`, `gateway`, `subscription`, ...) per model
  family, plus a per-agent override `executor.auth: {type: provider, name}`. Claude (native, SDK) and
  Codex (native, SDK) already turn a provider into `ANTHROPIC_BASE_URL`/headers or a Codex
  `model_providers` block. The Copilot SDK and ACP paths have no provider support.
- **Encrypted credential store**: the `connections` table (`secret_enc`, KMS or Vault cipher,
  `designs/CREDENTIAL_STORE.md`) and a provider-generic broker,
  `GET /hosts/{host_id}/credentials/{provider}`, that hands a session's host a credential on demand
  without persisting it. Only KMS and Vault ciphers exist, so a self-hosted server has none today.
- **Usage**: per session (`session_usage`) and per user per day (`SqlUserDailyCost`); nothing per
  project. **Budgets**: per session and per user.
- **Per-session env**: the runner's per-session registry (`runner/resource_registry.py`) reaches every
  harness process; `inner/agent_env.py` strips unknown variables.

## Prior art: T3 Code

T3 Code (open source) models a **provider instance**: one harness plus its credentials, environment,
config directory and model list. Sessions bind to an instance, never to a harness kind. Points worth
copying:

- Gateway keys go into the instance environment (`ANTHROPIC_BASE_URL` and `ANTHROPIC_AUTH_TOKEN`, with
  `ANTHROPIC_API_KEY` set empty), marked sensitive and masked in the UI.
- An instance gets its own config directory (`CLAUDE_CONFIG_DIR`, a separate `CODEX_HOME`), so the
  CLI's own login cannot leak into a gateway-routed session or the reverse.
- Credentials the instance did not configure are stripped from the child environment.
- Project overrides live on the server that owns them; there is no silent fallback to another
  configuration, and clients never substitute their own credentials.
- A thread may only move between instances that share a config directory.

T3 Code does not let outside tools manage keys through its API, and it does no cost attribution.
Omnigent would go further on both.

## Design

### Model access profile

A **model access profile** is the unit that owns a harness's model access for a project. Its fields
mirror a saved connection in the external LLM manager (checked against its connection and catalog
model classes), so the manager can push a connection as-is.

Connection-level fields:

| Field | Manager connection field | Used for |
|---|---|---|
| `name` | connection name (often the project name) | display; the profile's stable key is a separate `id` |
| `gateway_url`, `inference_url` | gateway URL, inference URL override | base URL every harness calls |
| `backend` | LiteLLM / Archestra / auto | building the inference route and reading budgets |
| `route`, `agent_id` | Archestra route (model router, OpenAI, Azure, ...) and agent id | e.g. `/v1/model-router/<agent_id>` |
| `api_key` | the connection's inference key (the project's virtual key) | auth on every request; write-only |
| `budget_key` (optional) | the separate reporting/management key | reading spend and budget from the gateway; write-only |
| `harness` families | which harnesses may use it | binding validation |
| `isolate_config` | none (Omnigent setting) | private config directory per harness, default on |

Per model, from the connection's model list:

| Field | Manager field | Used for |
|---|---|---|
| `id` | model ID | the name sent to the gateway |
| `display_name` | picker label | Omnigent's model picker |
| `default` | none (Omnigent setting) | the session's starting model |
| `wire_api` | verified or overridden wire API, "responses only" | Codex `wire_api`, chat vs responses for Copilot |
| `max_input_tokens`, `max_output_tokens`, `context_window` | limits | Codex `model_context_window`, Copilot limits, compaction |
| `supports_tools`, `supports_vision` | capabilities | refusing image attachments or tool use the model cannot take |
| `reasoning_efforts` | reasoning efforts | Omnigent's effort picker |
| `input_cost`, `output_cost` per token | prices | Omnigent's cost estimates |

The extension's Copilot-only settings (context tier workaround, "include in activation") have no
Omnigent equivalent and are ignored.

A project binds at most one profile per harness family. Precedence, highest first:
1. explicit agent `executor.auth`;
2. the project's profile;
3. the host default.

### Profile sources

1. **Host-configured BYOM.** The profile points at an existing host provider entry by name. The key
   never leaves the host. The server stores only the name and checks, via host readiness, that the
   host knows it.
2. **API-managed (for the LLM manager).**
   - The manager calls a scoped REST API to create profiles and bind them to projects. Write-only
     secrets: a key is accepted on create or update, never returned, and shown masked.
   - Keys are stored in the existing `connections` credential store, with `provider` set to the profile
     and `account_id` set to the project.
   - A new local cipher (an AES-GCM key from an env var or file) makes this usable on self-hosted
     servers without KMS or Vault.
   - At harness spawn, the runner fetches the key through the existing host credential broker. The key
     lives only in that harness process's environment and is never written to disk.
   - The manager authenticates with a narrowly scoped token. The token can manage profiles and project
     bindings but cannot run sessions.

### Applying a profile at spawn (runner, every harness)

| Harness | How the profile is applied |
|---|---|
| Claude (native, SDK) | `ANTHROPIC_BASE_URL`; key in `ANTHROPIC_AUTH_TOKEN` with `ANTHROPIC_API_KEY` empty; default model in `ANTHROPIC_MODEL` and the profile's models for the picker and tier variables; private config directory when isolated |
| Codex (native, SDK) | a generated `model_providers.<profile>` block with `base_url`, `env_key` and `wire_api`; `model` and `model_context_window` from the profile; the key in that env var; private `CODEX_HOME` (the Windows fork already stages one) |
| Copilot SDK | the SDK's BYOK provider settings, if the SDK supports them (research first) |
| Copilot CLI (ACP) | its BYOK env through the ACP passthrough, if supported; otherwise refuse under enforce |

Rules:
- **Strip** model credentials the profile did not set: no ambient `ANTHROPIC_API_KEY`, `OPENAI_API_KEY`
  or CLI login leaks into a profile-routed session.
- **Enforce** (project setting): if the session's harness cannot apply the project's profile, the
  session refuses to start with a clear reason instead of charging the wrong key.
- **Binding**: a session keeps its profile. A project change applies at the next harness spawn, and
  only to a compatible profile (same harness family and config isolation).
- **Policy context** gains `project` (id, name), so policies can scope by project.

### Accounting and budgets

- The gateway stays the bill of record (one virtual key per project) and **enforces** budgets. The
  LLM manager reads usage only from the gateway.
- Omnigent **shows** the budget and **warns**, it does not block. When a profile has a gateway
  configured, Omnigent reads the key's spend and limit from it:
  - LiteLLM `GET /key/info`;
  - Archestra's virtual-key endpoint.
  
  The UI shows spend against the limit on the project and in the session, and warns at configurable
  thresholds (for example 80% and 95%). When the gateway refuses a request over budget, the error is
  shown as a budget message, not a generic failure.
- Omnigent also keeps its own per-project usage for its UI: `project_id` on the daily rollup,
  `GET /v1/usage?group_by=project`. Subscription-backed sessions appear there as estimates, using the
  profile's model prices where it has them.

## Phases (each a separate upstream PR)

1. **Per-project usage** (server and UI only): `project_id` on the daily rollup with backfill,
   `group_by=project`, and `omnigent usage --project`. About 400 lines plus tests.
2. **Profiles from host BYOM**: the profile model, project binding (API and UI), runner resolution,
   credential stripping, config isolation, enforce, and the "project required" server setting.
   Claude and Codex first. About 800–1,100 lines.
3. **API-managed profiles**: the local cipher, the profile CRUD API with write-only secrets, the scoped
   token for the LLM manager, and fetching the key at spawn. About 700–1,000 lines.
4. **Copilot SDK and Copilot CLI**, after checking their BYOK support.
5. **Gateway budgets in the UI**: read spend and limits from LiteLLM and Archestra, show them, warn
   at thresholds, and turn over-budget refusals into clear messages. Request tags on a shared key
   only if a gateway ever needs them.

## Risks

- **Credential exposure.** API-managed keys reach only the harness process's environment. The agent
  can still read its own environment, as it can today with BYOK; the sandbox credential proxy
  (`designs/SANDBOX_CREDENTIAL_PROXY.md`) is the later hardening path.
- **Wrong-key spend.** Leaked ambient credentials or a silent fallback would charge the wrong project.
  Stripping and enforce mode exist for this.
- **Config isolation versus logins.** A private config directory means the harness's own sign-in is
  not reused. That is intended for gateway-routed profiles, but must be explained in the UI.
- **Copilot BYOK support** may be limited or vary between versions.

## Decisions (maintainer, 2026-12-07)

1. **Mandatory project:** a server setting, so new sessions can be required to have a project.
2. **Subscription-backed sessions:** Omnigent-side estimates are acceptable.
3. **Budgets:** read from the upstream gateway when configured. The gateway blocks; Omnigent shows the
   budget and warns as it gets close.
4. **Usage for the LLM manager:** only from the gateway, not from Omnigent.
5. **Gateways:** LiteLLM and Archestra, both on their latest versions.
6. **Keys:** either the BYOM already configured for each harness on the host, or managed by the LLM
   manager through the Omnigent API.
