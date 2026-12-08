# Project cost attribution: plan

Status: drafted 2026-12-07; revised the same day after the maintainer's answers and a design review.
Not started. Tracked as W-194 in `OPEN-WORK.md`. Generic by design, so every phase is an upstream
candidate; nothing here is Windows-specific. An upstream design issue comes later, not at this stage.

## Goal

Pick a project for a session, and Omnigent makes sure the agent uses that project's keys and models,
so the spend lands on the project.

- **Universal.** It works with Omnigent alone: connections can be managed in the Omnigent UI, the CLI
  or the REST API. An external tool (for example an LLM connection manager) is just another API
  client. Nothing depends on a particular tool.
- **Extend each harness, don't replace it.** Each harness's own configuration mechanism stays the
  source of truth where it has one (Codex profiles, Claude Code settings files). Omnigent selects and
  fills it in; it does not invent a parallel configuration.
- **The gateway does the accounting.** It issues one virtual key per project, records spend against
  it and enforces budgets. Supported gateways: LiteLLM and Archestra, both on their latest versions;
  any OpenAI- or Anthropic-compatible gateway works for routing.

## Why the failure modes matter more than the mapping

Translating a connection into each harness's format is routine. Attribution goes wrong in quieter
ways, and the design is built around preventing them:

- **A stray credential wins.** If a harness can still see the user's own sign-in or an ambient
  `OPENAI_API_KEY`, it may use it, and the spend lands on the wrong bill with no error.
- **A silent fallback.** A harness that cannot apply the project's connection runs on its default.
- **A provider switch under a running thread.** Codex threads and Claude sessions carry provider
  state; switching mid-thread breaks resume and splits one conversation across two bills.

## How it is done today, outside Omnigent

An IDE-side gateway connection manager stores connection profiles (gateway URL, one virtual key per
project, models) and activates one per new chat in GitHub Copilot. Requests carry only the project's
key; the gateway does the accounting and the manager reads usage back. Claude Code, Codex and Copilot
CLI are not covered.

## What Omnigent already has

- **Projects** (`SqlProject`, `/v1/projects`, `conversation_metadata.project_id`, the New Chat
  project picker, `session create --project-id`). They organise sessions; `config` holds launch hints,
  not enforced. Projects belong to one user.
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

T3 Code (open source) binds sessions to a **provider instance**: one harness plus its credentials,
environment, config directory and models.

- Gateway keys go into the instance environment (`ANTHROPIC_BASE_URL` and `ANTHROPIC_AUTH_TOKEN`, with
  `ANTHROPIC_API_KEY` empty), marked sensitive.
- An instance can have its own config directory (`CLAUDE_CONFIG_DIR`, a separate `CODEX_HOME`).
- Credentials the instance did not configure are stripped.
- There is no silent fallback to another configuration.
- A thread moves only between instances that share a config directory.

T3 Code has no API to manage keys and no cost attribution; Omnigent goes further on both.

## Design

### 1. Connection (model access profile)

A **connection** owns one harness family's model access for a project. Its fields match a typical
gateway connection, so any manager can push one as-is.

Connection-level fields:

| Field | Used for |
|---|---|
| `id`, `name` | stable key; display name (often the project name) |
| `gateway_url`, `inference_url` | the base URL every harness calls |
| `backend` | LiteLLM / Archestra / generic: building routes and reading budgets |
| `route`, `agent_id` | gateway-specific routes, e.g. Archestra's `/v1/model-router/<agent_id>` |
| `api_key` | the project's virtual key; write-only |
| `budget_key` (optional) | a separate reporting key for reading spend and limits; write-only |
| `harness` families | which harnesses may use it |
| `isolate_config` | own config directory per harness (default on for gateway connections) |

Per model:

| Field | Used for |
|---|---|
| `id`, `display_name`, `default` | the name sent to the gateway; Omnigent's picker; the starting model |
| `wire_api` | Codex `wire_api`; chat vs responses for Copilot |
| `max_input_tokens`, `max_output_tokens`, `context_window` | Codex `model_context_window`, Copilot limits, compaction |
| `supports_tools`, `supports_vision` | refusing tool use or images the model cannot take |
| `reasoning_efforts` | Omnigent's effort picker |
| `input_cost`, `output_cost` per token | Omnigent's cost estimates |

The model picker of a project session shows only the connection's models.

### 2. Where connections come from

Two sources, both available without any external tool:

1. **Harness-native (host).** The connection names the harness's own configuration:
   - Codex: a `[profiles.<name>]` entry in the host's `config.toml`, selected with `--profile`;
   - Claude Code: a settings file passed with `--settings`;
   - otherwise, an Omnigent host provider entry.

   The key never leaves the host. The server stores only the reference and checks through host
   readiness that the host has it.
2. **Server-managed (UI, CLI or API).** The connection, including its key, lives on the server.
   - Keys are write-only: accepted on create or update, never returned, shown masked.
   - They are stored in the existing `connections` credential store. A new local cipher (an AES-GCM
     key from an env var or a file) makes this usable on self-hosted servers without KMS or Vault.
   - At harness start the runner fetches the key through the existing host credential broker. The key
     lives only in that harness process's environment and is never written to disk.
   - Any external tool uses the same REST API with a narrowly scoped token that can manage connections
     and bindings but cannot run sessions.

### 3. Sharing without shared projects

Projects stay per user. **Connections can be shared**: a server-scoped connection, created by an
admin, can be bound by any allowed user's project. Several users' projects bound to the same shared
connection all spend on the same gateway key, so a team project works without adding project
sharing. A personal connection is visible only to its owner.

### 4. Binding and precedence

A project binds at most one connection per harness family. Precedence, highest first:
1. explicit agent `executor.auth`;
2. the project's connection;
3. the host default.

A server setting **project required** makes new sessions choose a project.

### 5. Applying a connection at harness start (runner, every harness)

| Harness | How the connection is applied |
|---|---|
| Codex (native, SDK) | Harness-native: `--profile <name>`. Server-managed: a generated `model_providers.<connection>` block (`base_url`, `env_key`, `wire_api`) plus `model` and `model_context_window`, with the key in that env var |
| Claude (native, SDK) | Harness-native: `--settings <file>`. Server-managed: `ANTHROPIC_BASE_URL`, key in `ANTHROPIC_AUTH_TOKEN` with `ANTHROPIC_API_KEY` empty, `ANTHROPIC_MODEL` and the tier model variables |
| Copilot SDK | Server-managed only: `create_session(provider={type: openai, base_url, api_key, wire_api, max_prompt_tokens})` and the connection's model |
| Copilot CLI (ACP) | Server-managed only: `COPILOT_PROVIDER_TYPE`, `_BASE_URL`, `_API_KEY`, `_WIRE_API`, `_MAX_PROMPT_TOKENS` and `COPILOT_MODEL` in the `copilot --acp` environment |

Rules, all in the runner so they hold for every harness:
- **Strip** every model credential the connection did not set: ambient API keys and the user's own
  sign-in. When `isolate_config` is on, the harness gets its own config directory (Claude
  `CLAUDE_CONFIG_DIR`, Codex `CODEX_HOME`; the Windows fork already stages a private Codex home).
- **Carry settings, not credentials, into an isolated directory.** Copy or reference the user's
  non-secret harness settings (permissions, plugins, user MCP servers, instructions) so an isolated
  session still behaves like the user's normal one. Credential files are never copied.
- **Enforce** (on by default for project sessions): if the harness cannot apply the connection, the
  session refuses to start with the reason, instead of running on another key.
- **Session binding**: a session keeps its connection. A project change takes effect at the next
  harness start, and only to a compatible connection (same harness family and isolation).
- **Policy context** gains `project` (id, name), so policies can scope by project.

### 6. Budgets

- The gateway enforces budgets. Omnigent **shows** them and **warns**; it never blocks on budget.
- With a `budget_key` (or the `api_key` where the gateway allows it), Omnigent reads spend and limit
  from the gateway: LiteLLM `GET /key/info`; Archestra's virtual-key endpoint.
- The project and the session show spend against the limit and warn at configurable thresholds (for
  example 80% and 95%).
- A gateway refusal over budget is shown as a budget message, not a generic model error.

### 7. Omnigent's own usage per project

Not built here. Upstream's Factory projects (`omnigent/factory/beta/cost.py`, flag `factory`) keep
approximate daily spend per project, per UTC day and root session, counting members' sessions. A
connection-routed project links to its Factory project id, and Omnigent's per-project spend comes
from Factory once the fork takes it (v0.25 or later). Subscription-backed sessions appear there as
estimates. External tools read usage from the gateway, not from Omnigent.

## Phases (each a separate upstream-sized PR)

1. **Harness-native connections for Claude and Codex.**
   - The connection model with the harness-native source; binding to projects (API, UI, CLI).
   - Runner resolution, credential stripping, isolated config directories with settings carried
     over, enforce, session binding, and the project-required setting.
   - The model picker limited to the connection's models; policy context `project`.
   - About 1,000–1,300 lines plus tests.
2. **Server-managed connections.**
   - Write-only key storage with the local cipher; connection CRUD in API, UI and CLI.
   - Shared (server-scoped) connections and their permissions; the scoped API token.
   - Fetching the key at harness start through the credential broker.
   - About 900–1,200 lines plus tests.
3. **Copilot SDK and Copilot CLI**, after checking their BYOK support.
4. **Gateway budgets**: read spend and limits from LiteLLM and Archestra, show them, warn at
   thresholds, and turn over-budget refusals into clear messages.
5. **Per-project usage in Omnigent**: dropped; taken from upstream Factory (section 7). What remains
   is linking a project to its Factory project id.

Every phase ships behind the `project_connections` release flag (default off, `designs/FEATURE_FLAGS.md`).

## Phase 2 as built

- **Cipher.** `OMNIGENT_CREDENTIAL_CIPHER=local` (or auto-detected) with `OMNIGENT_CREDENTIAL_LOCAL_KEY`
  (base64, 32 bytes) or `OMNIGENT_CREDENTIAL_LOCAL_KEY_FILE` (created owner-only when missing). A
  ciphertext written under another key refuses with a re-enter-the-secrets message; there is no in-place
  rotation.
- **API.** `/v1/managed-connections` (create, list, get, patch, delete); keys are write-only and shown
  masked. Personal connections are private; shared ones (`"shared": true`) are admin-only. A project binds
  one with `PUT /v1/projects/{id}/connections/{family}` and `{"source": "managed", "connection_id": ...}`.
- **Delivery.** Native Claude and Codex sessions fetch the key from
  `GET /hosts/{host_id}/credentials/managed_connections?connection=<id>` with the host launch token, so
  delivery needs a host that holds one (managed hosts). The key lives only in the harness process
  environment. The Claude and Codex SDK harnesses are still refused under enforce.
- **Token.** `OMNIGENT_MACHINE_SCOPE=connections` makes the machine client's tokens manage connections and
  project bindings only (no sessions, agents, hosts or runners). The machine principal stays non-admin, so
  it manages its own personal connections and projects; creating shared connections needs an admin session.

## Phase 3 as built (Copilot)

- **Family.** `copilot` is a connection family and a managed-connection harness. It binds managed
  connections only: Copilot has no configuration file a project could name, and an unbound Copilot
  session keeps the user's GitHub Copilot sign-in. It covers the Copilot SDK harness (`copilot`) and the
  Copilot CLI agent (`acp:copilot-cli`).
- **Delivery.** At session init the runner reads the routing labels from the init envelope and fetches
  the key from the credential broker (`omnigent/runner/copilot_connection.py`); every harness spawn of the
  session gets it as `OMNIGENT_COPILOT_PROVIDER` (URL and models) plus `OMNIGENT_MANAGED_CONNECTION_KEY`.
  The Copilot SDK harness turns that into the session `provider` and removes the key from its own
  environment; the Copilot CLI agent gets `COPILOT_PROVIDER_*` (`omnigent/inner/copilot_provider.py`). A
  failed fetch refuses the session. The provider type is `openai` (the gateways speak the OpenAI API).
- **Models.** The picker of a session bound to any managed connection lists that connection's models,
  its default first.

## Verification

- **Fake gateway.** A small local OpenAI- and Anthropic-compatible endpoint records the key and model
  of every request. The live check starts one session per harness under two projects and asserts that
  each request carried that project's key and model, never the user's own sign-in or a stray
  environment key. This proves attribution without a real gateway or real spend.
- **Unit tests** for each harness's translation, credential stripping, settings carry-over, enforce,
  session binding, write-only keys and the cipher.
- **Budget readers** tested against recorded LiteLLM and Archestra responses.

## Risks

- **Credential exposure.** Keys reach only the harness process's environment. The agent can still read
  its own environment, as it can today with BYOK. The sandbox credential proxy
  (`designs/SANDBOX_CREDENTIAL_PROXY.md`) is the later hardening path.
- **Isolated directories lose behaviour** if settings carry-over misses something. Mitigated by
  carrying settings explicitly and testing that an isolated session sees the user's permissions and
  MCP servers.
- **Copilot BYOK support** may be limited or vary between versions.
- **Upstream fit.** The change is large for an outside contribution. A design issue upstream should
  come before the first PR.

## Decisions (maintainer, 2026-12-07)

1. **Universal.** No dependency on any particular external tool. Connections are managed in Omnigent
   (UI, CLI, API); external tools are API clients.
2. **Harness-native first.** Use each harness's own configuration mechanism and extend it.
3. **Upstream design issue:** not at this stage; later.
4. **Project required:** the server config key `project_required: true` (replaces the former
   `OMNIGENT_PROJECT_REQUIRED` variable).
5. **Subscription-backed sessions:** Omnigent-side estimates are acceptable.
6. **Budgets:** read from the gateway; the gateway blocks; Omnigent shows and warns.
7. **Usage for external tools:** from the gateway only.
8. **Gateways:** LiteLLM and Archestra, latest versions.
9. **Shared connections:** created by server admins.
10. **Release flag:** the feature is behind `project_connections`; "project required" is a server
    config setting that applies only while the flag is on.
11. **Per-project spend:** no fork store; use upstream Factory's (section 7).
12. **Key delivery:** a host's runner may fetch a managed connection's key only for a session whose
    own project binds that connection; the key is never written to the host.
