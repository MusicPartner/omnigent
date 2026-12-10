# Managed connections (Windows fork)

A managed connection gives a project's sessions model access through a gateway
whose keys stay on the server. It is behind the `project_connections` release
flag (default off). Settings > Model connections creates and edits connections; a
project's settings bind one per harness (Claude, Codex, Copilot).

## Sub-features

- `save`: the form's sections, in order. **Connection**: name, backend
  (`generic`, `litellm`, `archestra`), gateway URL, route and, for Archestra, an
  optional agent ID; it shows the URL sessions call. **Harnesses**: the harnesses
  the connection serves, and on a personal Archestra connection which of them are
  passthrough (see `passthrough`). **Keys**: the **Inference API key** (`api_key`,
  a virtual chat key used for model discovery, tests and inference, not a personal
  platform key) and the **Passthrough key** (`passthrough_key`). Each key is shown
  and required only while a selected harness sends it; a stored key that no
  harness sends is kept and never sent. **Models** and **Test** follow, then
  **Usage reporting (optional)** (see `reporting`) and the Save and Cancel buttons,
  which are the form's last element. Keys are write-only and shown masked. The
  API keeps the field names `api_key`, `passthrough_key` (inference and
  passthrough, masked on read) and `budget_key` (reporting), and adds read-only
  `base_url` and `passthrough_families`.
- `reporting`: the **Reporting API key** sits in a collapsed **Usage reporting
  (optional)** area, not next to the required key. The server reads it in one
  place: Archestra model details during Discover (`_archestra_catalog` in
  `omnigent/gateway_discovery.py`). On LiteLLM the key is stored and never read by
  the server. The area shows only while a harness uses the Inference API key, and
  never for a generic gateway.
- `archestra-route`: an empty route on an `archestra` connection means
  `/v1/model-router` on the server, for discovery, tests and sessions, unless
  the gateway URL already ends in a `/v1` path. The form prefills that route.
  An agent ID is stored in the route as `/v1/model-router/<agent ID>`, so the
  API and stored connections stay compatible.
- `discover`: models are listed with the Inference API key, for the harnesses
  that send it. **Discover models** makes one gateway call with `api_key`. A
  harness on passthrough is not listed (the server holds no login for it, and the
  passthrough key only names the person), and a connection with no harness on the
  Inference API key has no list to discover. A model is offered only to the
  harnesses the listing covers; a model added by hand for a passthrough harness is
  not reported as gone. Discover and Test use the saved connection, so they are
  off until a changed URL, route, agent ID, key or harness set is saved. Each
  model shows its vendor family, wire API (Responses or Chat Completions), tools,
  vision and reasoning, and the harnesses it suits: Codex takes Responses models,
  Claude takes `claude-*` models, Copilot takes any model with a known API.
  Discovery reads metadata only.
- `select`: tick the models each harness may use and pick each harness's
  default. Save stores them in the connection's `models`. A rediscovery keeps
  the selection and drops models the gateway no longer lists, after a
  non-empty listing only; a model added by hand for a harness that was not
  listed stays.
- `test`: the **Test** section sends one short prompt to the chosen model over the
  chosen API when you press **Send test** (it may cost tokens). It tests as one
  harness (`family` in the request) with the Inference API key, and is off for a
  harness on passthrough. For a Claude model the default is the Anthropic Messages
  call Claude Code makes, at `<anthropic base URL>/v1/messages` (see
  `claude-endpoint`).
- `claude-endpoint`: Claude Code gets its own base URL and model name from the
  server (`anthropic_base_url` and each model's `anthropic_id` in the delivered
  connection; `anthropic_base_url` and `anthropic_model_name` in
  `omnigent/managed_connections.py`). Archestra: `<root>/v1/anthropic` (with
  `/<profile UUID>` when the gateway URL or route ends in
  `/v1/model-router/<profile UUID>`) and the bare model name
  (`claude-haiku-5-5`); only `anthropic:` models are offered to Claude, and a
  model picked in the session picker (the stored id) is delivered as that bare
  name, for SDK and native Claude alike. LiteLLM and generic: the gateway URL
  plus route with any `/v1...` tail removed, and the id unchanged
  (`heroma/claude-haiku-5-5`); leave the LiteLLM route empty. A hand-made
  Archestra model entry with no `harnesses` list follows the same rule as
  discovery: only `anthropic:` (or unprefixed) ids are offered to Claude, so
  `github-copilot:claude-x` goes to Copilot only (`served_over_messages` in
  `omnigent/gateway_models.py`).
- `passthrough`: a personal Archestra connection can name passthrough harnesses
  (`passthrough_families`, a subset of `harnesses`). A passthrough harness keeps
  its own login on the host and sends the connection's `passthrough_key` only to
  name the person to Archestra (`X-Archestra-Virtual-Key`). Claude, Codex and
  Copilot are the only harnesses that can take it, and only on a personal
  Archestra connection: a shared connection cannot hold one because the key names
  one person, and LiteLLM and generic gateways take none. Every other harness
  sends the Inference API key (`api_key`). The two keys are never used in each
  other's place. A save is refused for passthrough on a shared or non-Archestra
  connection, for a family not in `harnesses`, and for a required key left out
  ("passthrough_key is required: ..." or "api_key is required: ...")
  (`omnigent/managed_connections.py`). Delivery per primary harness:
  - Claude (native and SDK): keeps its claude.ai login. `ANTHROPIC_BASE_URL` is
    the Archestra Anthropic endpoint and `ANTHROPIC_CUSTOM_HEADERS` carries
    `X-Archestra-Agent-Id: anthropic_claude_code` and
    `X-Archestra-Virtual-Key: <passthrough key>`; no token is set. Archestra:
    `claudeCustomHeaders` in
    `platform/backend/src/services/agent-connection-setup/agents/claude-code.ts`;
    Claude Code: "Subscriptions and gateways" in
    https://code.claude.com/docs/en/llm-gateway (a base URL alone keeps the
    subscription). The header block and endpoint are pinned in the session's
    private `--settings` file (`claude_settings_env` in
    `omnigent/runner/managed_connection_delivery.py`).
  - Codex (native and SDK): keeps its own login through the generated provider
    `omnigent_managed` with `base_url = <root>/v1/openai` (plus `/<profile UUID>`
    when the route names one; `openai_base_url`), `wire_api = "responses"`,
    `requires_openai_auth = true`, no `env_key`, `http_headers` with
    `X-Archestra-Agent-Id: openai_codex`, and the passthrough key in
    `env_http_headers` (`X-Archestra-Virtual-Key` read from
    `OMNIGENT_MANAGED_CONNECTION_KEY`), so the key is in the process environment
    and not in a launch argument. The model is sent by its bare name
    (`openai:gpt-x` as `gpt-x`). Codex then authenticates with its own stored
    login (ChatGPT or API key): an isolated session keeps the login files it
    otherwise drops. Archestra: `codexBashSections` and
    `codexAttributionHeaderLines` in
    `platform/backend/src/services/agent-connection-setup/agents/codex.ts`.
    Codex: `requires_openai_auth`, `http_headers` and `env_http_headers` of
    `ModelProviderInfo` in `codex-rs/model-provider-info/src/lib.rs`, and
    `resolve_provider_auth` in `codex-rs/model-provider/src/auth.rs`
    (github.com/openai/codex): a provider with `requires_openai_auth` and no
    `env_key` sends the stored login.
  - Copilot (SDK and CLI): the provider is Archestra's GitHub Copilot route,
    `<root>/v1/github-copilot` (with `/<profile UUID>` when the route names one;
    `copilot_base_url`). The provider key is the host's own GitHub Copilot OAuth
    token, and the headers are `X-Archestra-Agent-Id: github_copilot_cli` and
    `X-Archestra-Virtual-Key: <passthrough key>`. The runner reads the token only
    from the `github.com` entry of `apps.json` (or `hosts.json`) in the
    `github-copilot` config directory (`%LOCALAPPDATA%` on Windows,
    `~/.config` elsewhere) when the harness starts. It goes only into that
    harness's environment: the server never receives, stores or logs it
    (`omnigent/runner/copilot_github_token.py`,
    `copilot_passthrough_provider` in `omnigent/runner/managed_connection_delivery.py`).
    Archestra: `copilotGithubLinkBash` in
    `platform/backend/src/services/agent-connection-setup/agents/copilot-cli.ts`;
    Copilot CLI: `copilot help providers-env` (Copilot CLI 1.0.124).
  - Every other harness (Claude, Codex, Copilot not on passthrough) sends the
    Inference API key as before.
- `refusal`: a session whose connection stores no key of the kind its harness
  sends is refused at launch, never started on another key or an ambient
  credential. The messages name the key to add: "Claude on this project's
  connection keeps your own login and needs a passthrough key, and the connection
  has none. Add the passthrough key under Settings > Model connections, then start the
  session again." (or "... needs an Inference API key ..."). A Copilot session on
  passthrough on a host with no GitHub Copilot sign-in is refused with a message
  to sign in to GitHub Copilot on this host (run `copilot` and use /login). The
  credential reply carries `{"connected": false, "problem":
  "passthrough_key_missing" | "connection_key_missing"}` and the runner refuses
  the launch (`omnigent/server/managed_connection_broker.py`,
  `omnigent/runner/managed_connection_delivery.py`). The message reaches the
  session for every harness: an SDK harness publishes it as the failed turn's
  error; a native launch puts it in the start failure (instead of a pointer to
  the runner log) and the server keeps it as the session's `last_task_error`
  (`omnigent/_fork/project_connection_refusal.py`).
- `compat`: a connection stored with `auth_mode: subscription_passthrough` (before
  `passthrough_families`) reads as passthrough for Claude, and its `api_key` is
  the passthrough key; it has no Inference API key. A request that still sends
  `auth_mode` is read as the current fields: `subscription_passthrough` becomes
  `passthrough_families: ["claude"]` with the key as `passthrough_key`, and
  `virtual_key` clears the passthrough families (`without_auth_mode` in
  `omnigent/managed_connections.py`). Claude Code keeps its own claude.ai login:
  a gateway credential variable or `apiKeyHelper` would replace it with per-token
  billing. A session in a project without such a connection keeps the host's own
  Claude settings unchanged (the runner keeps the host's Claude config directory
  and `CLAUDE_CODE_OAUTH_TOKEN`, and strips every other credential). Omnigent
  never stores or delivers a claude.ai OAuth or setup token. Leave the model list
  empty to use Claude Code's own default, or list Claude model names.
- `attribution`: with the `connection_attribution_headers` release feature on,
  the broker returns server-owned reporting headers, delivered to every harness:
  LiteLLM `x-litellm-tags: omnigent-project:<project id>` and
  `x-litellm-session-id: <session id>`; Archestra `X-Archestra-Session-Id: <session id>`
  only (its agent attribution is left to its own client detection; group projects
  with a per-connection profile route). Claude gets them in
  `ANTHROPIC_CUSTOM_HEADERS`, Codex in the provider's `http_headers`, the Copilot
  SDK in provider `headers` and the Copilot CLI in `COPILOT_PROVIDER_HEADERS`
  (newline-separated `Name: Value` lines). They are labels for reporting: a key holder can fake them.
- `sdk`: the Claude SDK (`claude-sdk`) and Codex SDK (`codex`) harnesses take a
  managed connection like the native ones, so an enforcing project no longer
  refuses them. The runner fetches the key at session start and hands the harness
  one environment variable; the harness drops every ambient `ANTHROPIC_*`,
  `CLAUDE_CODE_OAUTH_TOKEN`, `OPENAI_*` and `CODEX_API_KEY` value and applies the
  connection's own (the Claude endpoint is also pinned in the CLI's `--settings`,
  over a user settings file). The key is only in the environment: Claude's CLI gets
  `ANTHROPIC_AUTH_TOKEN`, Codex a generated provider that reads it from an env var.
  A Claude SDK session on passthrough keeps its claude.ai login, as the native
  harness does. A session whose model the connection does not offer runs
  its default. A harness-native binding (Codex profile, Claude settings file) still
  refuses these two harnesses under enforce: they have no launch flag for it.
- `enforce coverage`: enforce covers every session in the project. Harness aliases
  (`claude`, `github-copilot`) resolve to their family. An `auto` harness, and a bare
  `acp:<slug>` agent that takes no managed connection (only `acp:copilot-cli` does) while
  any connection enforces, are refused. The `claude_sdk` executor type counts as `claude-sdk`. Filing an unrouted
  session into an enforcing project is refused. A fork that switches agent, or whose
  source was never routed, takes the project's connection for its own harness.
  Managed sessions keep only the host operator's proxy and CA variables; a repository
  settings file or agent spec cannot add one: a proxy set only in the `env` of
  `~/.claude/settings.json` is blanked, so set it in the host environment. A gateway URL needs https (a loopback
  address or `localhost` may use http) and a plain port; Claude.ai OAuth tokens are refused as keys.
- `errors`: Discover and Test failures say what to fix and quote the gateway's
  own error message, scrubbed of keys and cut to 300 characters. 401 or 403:
  "The gateway rejected the inference API key (HTTP 401)"; on Archestra it adds
  that the key must be a virtual chat key with providers or subscriptions
  mapped, not a personal platform API key. 404: "This route does not exist on
  the gateway: <path>" (Archestra: use `/v1/model-router`). No connection:
  "Cannot reach <origin>". An origin outside the allow-list names
  `managed_connections.allowed_gateway_origins`.
- `auto`: a harness on the Inference API key that no configured model covers is
  offered every discovered model that suits it, marked **auto**, on save. A
  passthrough harness gets no automatic models: discovery does not list it, so it
  runs the models listed for it, else its own default. The
  cheapest suitable one (a small tier such as haiku, mini or luna, else the
  first) is that harness's default. Choosing models for a harness replaces its
  automatic list; the next pick drops models the gateway no longer lists. A
  connection holds at most 64 models: beyond that the defaults come first, the
  rest follow in discovery order, and the connection says how many were left out. When the gateway cannot be reached the pick is retried when a
  session starts or the model picker loads, at most once a minute; until then
  the harness runs on its own default model and the connection shows why.
- `picker`: a session in a bound project lists the connection's models for its
  harness, default first and preselected. Codex runs the picked model; Claude
  maps every tier to the connection's default Claude model.
- `sweep`: a changed gateway URL, backend or route, a deleted connection, or a
  project that drops or replaces its binding ends the runner of the sessions using
  the connection (their `omnigent.managed_connection` label). A changed
  `passthrough_key` restarts the idle sessions of the passthrough harnesses, a
  changed `api_key` restarts the idle sessions of the others, and a harness moved
  between the two restarts its sessions, so their next turn fetches the new key; a
  session mid-turn finishes on its old key. A gateway change touches every session
  of the connection. A deleted or
  unbound connection stops sessions whose project enforced it, with a note on the
  session (written once the runner has ended), and restarts the rest on the host's own
  login: both routing labels are cleared. A deleted project does the same, with its own
  note. Only a changed value counts: a save that sends the stored gateway fields back (a
  rename) neither runs discovery nor restarts sessions. `PATCH /v1/projects/{id}` with
  changed `config.connections` sweeps like the family routes. A project that rebinds the family from one managed
  connection to another relabels its sessions to the new one and restarts the idle ones, so
  their next turn fetches the new key; a swap to a harness-native binding stops them as an
  unbind does. The `PATCH` and `DELETE` responses carry `sessions` (`affected`, `restarted`,
  `stopped`, `kept_running`); the project connection routes carry `connection_sessions`,
  plus `relabelled` when sessions moved to the new connection.

## How to get to it (user POV)

- `settings`: Settings > Model connections (`/settings/connections`).
- `project`: project settings > Model connections, per harness.
- `api`: `POST /v1/managed-connections/{id}/discover` and
  `POST /v1/managed-connections/{id}/test` with
  `{"model", "api": "responses"|"chat"|"messages", "confirm": true}` and
  optional `"family"`. `POST` and `PATCH /v1/managed-connections` take `harnesses`,
  `passthrough_families`, `api_key` and `passthrough_key`; a key left out is kept
  and `null` removes it. A runner fetches a session's key with
  `GET /v1/managed-connections/{id}/session-credential`. There are no per-person
  key routes: `/v1/connection-keys`, `/v1/connection-passthrough-keys` and
  `/v1/connection-capabilities` are removed.

### Configure a managed connection

Manual setup works: a new connection offers every suitable model per harness.
Discover lets you narrow the choice.

Operator (server config, once):

1. Turn on the flag: `OMNIGENT_FEATURES=project_connections`, and configure the
   credential cipher (`OMNIGENT_CREDENTIAL_LOCAL_KEY_FILE`).
2. List the gateways the server may call for discovery, tests and automatic
   models, as origins:

   ```yaml
   managed_connections:
     allowed_gateway_origins:
       - https://gateway.example.com
   ```

   With the list set, a connection to another origin cannot be saved. Without
   it, connections still save and sessions still use them, but the server
   calls no gateway: Discover and Test are refused and no model is picked
   automatically. The server never follows a redirect from a gateway.

User:

1. Settings > Model connections > **New connection**: name, backend, gateway URL,
   route (Archestra prefills `/v1/model-router`; empty on LiteLLM), optional
   Archestra agent ID, the harnesses, which of them use the passthrough key
   (personal Archestra connections only), the Inference API key and the Passthrough
   key when a harness uses each, optional Reporting API key. **Create
   connection**. Harnesses on the Inference API key without models are offered
   every suitable model, the cheapest as default.
2. **Edit** > **Discover models**, tick models per harness, pick defaults,
   **Save changes**.
3. In **Test**, choose the default of each harness and **Send test**. For Claude, a failed Anthropic Messages
   test means the gateway does not serve Anthropic Messages for this key and
   model (Archestra: map an Anthropic provider to the key).
4. Open the project's settings > Model connections and bind the connection per harness.

## Driving it with the repro environment

Preconditions: a local stack with `project_connections` on, the credential cipher configured, and an
example gateway origin in `managed_connections.allowed_gateway_origins`; then follow the user steps above.
Unit coverage:

- Classification and per-harness defaults: `tests/test_gateway_models.py`.
- Discovery per backend, allow-list, redirects, model tests, error messages:
  `tests/test_gateway_discovery.py`.
- Effective Archestra route: `tests/test_managed_connections.py`.
- SDK harness delivery (enforce, runner handoff, harness environment):
  `tests/test_project_connections_sdk.py`, `tests/runner/test_harness_connection_delivery.py`,
  `tests/inner/test_sdk_connection_handoff.py`.
- Automatic models, partial lists, failure fallback, explicit replacement:
  `tests/test_managed_connection_auto_models.py`.
- Routes and the release flag: `tests/server/routes/test_managed_connection_discovery_api.py`.
- Session restart and stop on key change, delete and unbind:
  `tests/server/routes/test_fork_connection_session_sweep.py`.
- Passthrough (key requirements and masking, per-harness delivery, the Copilot
  provider and sign-in refusal, key-change restarts, discovery and test
  refusals, `auth_mode` compatibility, removed per-person routes):
  `tests/server/routes/test_fork_connection_passthrough.py`,
  `tests/runner/test_fork_passthrough_delivery.py`.
- Form flow: `web/src/components/connections/connections.test.tsx`,
  `web/src/components/connections/connectionAccess.test.tsx`,
  `web/src/lib/connectionsForm.test.ts`, `web/src/lib/connectionsAccess.test.ts`.

## Gotchas

When a turn fails:

- The connection row says "No automatic model for ...": the gateway was not
  reachable or not allowed when the pick ran; the harness used its own default
  model, which the gateway may not serve. Fix the gateway or allow-list, or
  choose models by hand.
- Test the model the session ran. `access` (403) means the key may not use that
  model; `not_served` (404) means the route does not serve that API; `auth`
  (401) means the inference API key is wrong.
- Archestra 401 "Model router requests require a mapped virtual API key": the
  inference field holds a personal platform API key, or a virtual key with no
  providers or subscriptions mapped. Put the virtual chat key there; the
  personal platform key belongs in Reporting API key.
- A session refuses to start with "needs a passthrough key" or "needs an Inference
  API key": the connection stores no key of the kind that harness sends. Add the
  key under Settings > Model connections. The other key is never used instead.
- Copilot on passthrough is refused with the GitHub Copilot sign-in message: run
  `copilot` and use /login on that host.
- Codex on passthrough answers 401 from the gateway: Codex has no login on that
  host (`codex login`), or Archestra rejected the passthrough key.
- A harness on passthrough has no discovered models, and its default model
  is not served: list model names for it by hand in the connection.
- A Claude test on Archestra fails with `not_served` or an auth error: the key
  has no Anthropic provider mapped. Claude calls `<root>/v1/anthropic`, not the
  model router.
