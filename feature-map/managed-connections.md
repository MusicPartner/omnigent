# Managed connections (Windows fork)

A managed connection gives a project's sessions model access through a gateway
whose key stays on the server. It is behind the `project_connections` release
flag (default off). Settings > Connections creates and edits connections; a
project's settings bind one per harness (Claude, Codex, Copilot).

## Sub-features

- `save`: the form's sections, in order. **Connection**: name, backend
  (`generic`, `litellm`, `archestra`), gateway URL, route and, for Archestra, an
  optional agent ID; it shows the URL sessions call. **Access**: see `access`.
  **Keys**: the **Inference API key** (a virtual chat key used for model
  discovery and inference, not a personal platform key), shown and required only
  while a harness uses the connection key; otherwise the group says the
  connection stores none and the server does not ask for `api_key`. **Models**
  and **Test** follow, then **Usage reporting (optional)** (see `reporting`) and
  the Save and Cancel buttons, which are the form's last element. Keys are
  write-only and shown masked; the connection row shows each harness's access
  ("Claude: own login · Codex: connection key · Copilot: personal chat key") and
  names each key. The API keeps the field names `api_key` (inference) and
  `budget_key` (reporting) and adds read-only `base_url`, `access` and
  `api_key_kind`.
- `reporting`: the **Reporting API key** sits in a collapsed **Usage reporting
  (optional)** area, not next to the required key. The server reads it in one
  place: Archestra model details during Discover
  (`_archestra_catalog` in `omnigent/gateway_discovery.py`), whichever key lists
  the models, so it also serves harnesses on personal chat keys. On LiteLLM the
  key is stored and never read by the server. The area shows for Archestra while
  a harness can be discovered (connection key or personal chat key), for LiteLLM
  while a harness uses the connection key, and never for a generic gateway or a
  connection whose harnesses are all on own login.
- `archestra-route`: an empty route on an `archestra` connection means
  `/v1/model-router` on the server, for discovery, tests and sessions, unless
  the gateway URL already ends in a `/v1` path. The form prefills that route.
  An agent ID is stored in the route as `/v1/model-router/<agent ID>`, so the
  API and stored connections stay compatible.
- `discover`: models are per harness, and each harness is listed with the key
  its sessions send. **Discover models** makes one gateway call per distinct
  key: the connection's Inference API key for the harnesses on it, and the
  signed-in person's own personal chat key for each harness on personal keys. A
  harness on own login is not listed (the server holds no login), nor one whose
  personal chat key the person has not stored; the form says so per harness and
  model names can be added by hand. A model is offered only to the harnesses
  whose key listed it: a model the connection key lists cannot be ticked for a
  harness that was listed with another key. The reply's `sources` names, per
  harness, the key used (`connection` or `personal`) or why none was. Discover
  is hidden when the person has no key for any harness. Discover and Test use
  the saved connection, so they are off until a changed URL, route, agent ID,
  key or access is saved. Each model shows its vendor family, wire API
  (Responses or Chat Completions), tools, vision and reasoning, and the
  harnesses it suits: Codex takes Responses models, Claude takes `claude-*`
  models, Copilot takes any model with a known API. Discovery reads metadata
  only.
- `select`: tick the models each harness may use and pick each harness's
  default. Save stores them in the connection's `models`. A rediscovery keeps
  the selection and drops models the gateway no longer lists, after a
  non-empty listing only; a model added by hand for a harness that was not
  listed stays.
- `test`: the **Test** section sends one short prompt to the chosen model over the
  chosen API when you press **Send test** (it may cost tokens). It tests as one
  harness (`family` in the request) with the key that harness sends, names that
  key before sending and in the result ("Tested with your personal chat key"),
  and is off for a harness on own login or without a key of the person's. For a
  Claude model the default is the Anthropic Messages call Claude Code makes, at
  `<anthropic base URL>/v1/messages` (see `claude-endpoint`).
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
- `access`: the **Access** block has one row per harness family the server
  lists: a checkbox (the connection serves it) and a select with only the access
  modes the server allows, each with a one-line hint for that harness. The modes,
  stored per family in `access`:
  - `connection_key` (default): the harness sends the connection's Inference
    API key.
  - `own_login`: the harness keeps each person's own login on their host, and
    that person's passthrough key only identifies them to Archestra. Claude and
    Codex on Archestra; delivery below.
  - `personal_key`: the harness sends the session owner's own personal chat key
    as its inference key, delivered exactly like a connection key
    (`ANTHROPIC_AUTH_TOKEN`, the Codex provider's `env_key`, the Copilot
    provider key for the SDK and the CLI). The gateway then uses the providers
    and subscriptions mapped to that person's key: an Anthropic key or
    subscription, a ChatGPT/Codex subscription, a GitHub Copilot subscription.
    This is how Copilot runs on a person's own subscription. Source: the
    organisation's LLM Manager documentation ("Personal chat key and Centrally
    supplied chat key follow the same flow", "configure the virtual chat key's
    explicit subscription mappings", and the glossary entries Inference API key
    and Provider subscription credential): a person imports their local GitHub
    Copilot or ChatGPT/Codex sign-in into the gateway as their subscription
    credential, mapped to their personal virtual chat key, and a client that
    sends that key as its normal inference key runs on that subscription.
  The server owns the matrix (`ACCESS_CAPABILITIES` in
  `omnigent/gateway_models.py`) and serves it at `GET /v1/connection-capabilities`
  (families with labels, modes, the key kind each mode needs, and per backend
  and family the allowed modes), so the form renders whatever it reports and a
  new harness or mode is a server change:

  | Backend | Claude | Codex | Copilot |
  | --- | --- | --- | --- |
  | `generic` | connection key | connection key | connection key |
  | `litellm` | connection key, personal key | connection key, personal key | connection key, personal key |
  | `archestra` | connection key, own login, personal key | connection key, own login, personal key | connection key, personal key |

  LiteLLM takes `personal_key` because a LiteLLM per-person virtual key is
  delivered the same way; a generic gateway has no per-person key the server
  knows of. The server refuses a mode outside the matrix, and a mode for a
  harness the connection does not serve. `access` in a request names every
  served family's mode (one left out uses the connection key). Older clients
  keep working: `own_login` (a list) sets the own-login families and keeps the
  personal-key ones, the reply still carries `own_login`, and a connection
  stored with only `own_login` reads as that access.
  When a session's family is on a personal mode, the session-credential reply
  carries the session owner's own key for that family and the connection's
  gateway origin, never the connection's key or another person's: with
  `auth_mode: subscription_passthrough` on own login, `virtual_key` on personal
  keys. An owner without the key gets `{"connected": false, "problem":
  "passthrough_key_missing" | "personal_key_missing"}` and the runner refuses
  the launch (see `refusal`) (`omnigent/server/managed_connection_broker.py`,
  `fetch_managed_connection`). Own-login delivery per harness, each following
  the setup Archestra generates for that client and the harness's own
  documentation:
  - Claude (native and SDK): exactly the `auth-mode` subscription delivery
    below. Archestra: `claudeCustomHeaders` in
    `platform/backend/src/services/agent-connection-setup/agents/claude-code.ts`;
    Claude Code: "Subscriptions and gateways" in
    https://code.claude.com/docs/en/llm-gateway.
  - Codex (native and SDK): the generated provider `omnigent_managed` with
    `base_url = <root>/v1/openai` (plus `/<profile UUID>` when the route names
    one; `openai_base_url`), `wire_api = "responses"`,
    `requires_openai_auth = true`, no `env_key`, `http_headers` with
    `X-Archestra-Agent-Id: openai_codex`, and the passthrough key in
    `env_http_headers` (`X-Archestra-Virtual-Key` read from
    `OMNIGENT_MANAGED_CONNECTION_KEY`), so the key is in the process environment
    and not in a launch argument. The model is sent by its bare name
    (`openai:gpt-x` as `gpt-x`). Codex then authenticates with its own stored
    login (ChatGPT or API key): an isolated session keeps the login files it
    otherwise drops. Archestra: `codexBashSections` and
    `codexAttributionHeaderLines` in
    `platform/backend/src/services/agent-connection-setup/agents/codex.ts`
    (same provider shape, with the key in `http_headers`). Codex:
    `requires_openai_auth`, `http_headers` and `env_http_headers` of
    `ModelProviderInfo` in `codex-rs/model-provider-info/src/lib.rs`, and
    `resolve_provider_auth` in `codex-rs/model-provider/src/auth.rs`
    (github.com/openai/codex): a provider with `requires_openai_auth` and no
    `env_key` sends the stored login.
  - Copilot: own login is not offered. `copilot help providers-env` and
    `copilot help environment` (Copilot CLI 1.0.124) document a custom provider
    as used "instead of GitHub Copilot's model routing" with "GitHub
    authentication isn't required", and no setting forwards the Copilot sign-in
    to a provider. Archestra's Copilot passthrough (`copilotGithubLinkBash` in
    `.../agents/copilot-cli.ts`) instead puts a GitHub OAuth token in the
    provider API key, taken from another tool's token file
    (`~/.config/github-copilot/apps.json`) or a device flow under a VS Code
    client identity; Omnigent has no such credential handling. A person's
    Copilot subscription is reached with `personal_key` instead.
- `your-keys`: **Your keys** on Settings > Connections holds the person's own
  keys, keyed by gateway origin (`scheme://host[:port]`), harness family and
  kind: a **passthrough key** (own login) or a **personal chat key**. It shows
  one key field per harness that a connection the person can use runs on a
  personal mode, with **Save key**, **Replace key** and **Remove key**, plus any
  other key they stored; a key that is missing says its sessions are refused.
  **Add a key** stores one ahead of time: the gateway is chosen from the
  Archestra and LiteLLM connections the person can see, or typed as a URL, then
  the harness and the key kind that harness takes there. Archestra's docs
  (`docs/pages/llm-proxy/authentication/index.md`, "Passthrough Virtual Keys"):
  a passthrough key "only says who you are" and "belongs to one person". Keys
  are stored in the encrypted credential store under the person's own user id
  (`omnigent/person_keys.py`), returned only masked, and read only for that
  person's own sessions, discovery and tests: no other user and no admin can
  list, use or delete them, and a scoped connections API token does not reach
  the routes. A passthrough key stored before per-harness keys (one per gateway,
  no family) is not migrated: it keeps serving every harness on own login at
  that gateway until the person stores a key for that harness, and the section
  shows it with **Remove key**. Saving or removing a key restarts only that
  person's idle sessions that send it (the family and mode it serves, on
  connections at that gateway); a session mid-turn finishes on the old key, and
  other people's sessions are untouched.
- `refusal`: a session whose owner lacks the key its access mode needs is
  refused at launch, never started on the connection's key or an ambient
  credential: "Codex on this project's connection uses your personal chat key,
  and you have no personal chat key for `<gateway>`. Add your Codex personal
  chat key under Settings > Connections > Your keys...". The message reaches the
  session for every harness: an SDK harness publishes it as the failed turn's
  error; a native launch puts it in the start failure (instead of a pointer to
  the runner log) and the server keeps it as the session's `last_task_error`
  (`omnigent/_fork/project_connection_refusal.py`).
- `auth-mode`: the stored-key form of Claude own login, kept for connections
  created before `access` and for API clients that send `auth_mode`: personal
  Archestra connections only (`auth_mode: subscription_passthrough`; default
  `auth_mode: virtual_key`). It behaves as Claude on own login whose
  passthrough key is the connection's own `api_key` instead of a key under
  Your keys, so it keeps working unchanged after an upgrade. It reports
  `access: {"claude": "own_login"}`, `own_login: []` and
  `api_key_kind: "passthrough"`; the form and the row label its key
  **Passthrough key**, and choosing an access mode for Claude in the form moves
  it to the per-person form (`auth_mode: virtual_key` with `access`). A subscription connection stores only
  the person's Archestra passthrough key (the `api_key` field), serves Claude
  only and delivers `ANTHROPIC_BASE_URL` plus `ANTHROPIC_CUSTOM_HEADERS`
  (`X-Archestra-Agent-Id: anthropic_claude_code` and
  `X-Archestra-Virtual-Key: <key>`, as Archestra's own Claude Code setup sends
  them) and no token, so Claude Code keeps its own claude.ai login: per Claude
  Code's gateway docs (https://code.claude.com/docs/en/llm-gateway, "Subscriptions
  and gateways"), a base URL alone keeps the subscription, while a gateway
  credential variable or `apiKeyHelper` replaces it with per-token billing. A
  session in a project without such a connection keeps the host's own Claude
  settings unchanged (the runner keeps the host's Claude
  config directory and `CLAUDE_CODE_OAUTH_TOKEN`, and strips every other
  credential). Omnigent never stores or delivers a claude.ai OAuth or setup
  token. The session's private settings file pins the headers (including the
  passthrough key, which only names the person) so no user or repository
  settings file can change them. Discover and Test return a message instead of
  calling the gateway: they would need the person's login. Leave the model list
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
  A subscription connection runs the Claude SDK on the host's claude.ai login, as
  the native harness does. A session whose model the connection does not offer runs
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
- `auto`: a harness on the connection key that no configured model covers is
  offered every discovered model that suits it, marked **auto**, on save. A
  harness on own login or personal keys gets no automatic models (one person's
  key must not choose a shared connection's models): it runs the models listed
  for it, else its own default. The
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
- `sweep`: a changed key, gateway URL or route, a deleted connection, or a project that
  drops or replaces its binding ends the runner of the sessions using the connection
  (their `omnigent.managed_connection` label). A changed key restarts idle sessions, so
  their next turn fetches it; a session mid-turn finishes on its old key. A deleted or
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

- `settings`: Settings > Connections (`/settings/connections`).
- `project`: project settings > Connections, per harness.
- `api`: `POST /v1/managed-connections/{id}/discover` and
  `POST /v1/managed-connections/{id}/test` with
  `{"model", "api": "responses"|"chat"|"messages", "confirm": true}` and
  optional `"family"`. `GET /v1/connection-capabilities`. `access` (and the
  older `own_login`) on `POST` and `PATCH /v1/managed-connections`; `api_key`
  only while a family uses the connection key. A person's own keys:
  `GET /v1/connection-keys`, `PUT` with
  `{"gateway_url", "kind": "passthrough"|"personal_chat", "family", "key"}` and
  `DELETE /v1/connection-keys/{id}`; `PUT` and `DELETE` carry `sessions`. The
  older `/v1/connection-passthrough-keys` routes stay: `PUT` with
  `{"gateway_url", "key"}` stores a passthrough key for every family at the
  gateway, and `GET` lists only those.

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

1. Settings > Connections > **New connection**: name, backend, gateway URL,
   route (Archestra prefills `/v1/model-router`; empty on LiteLLM), optional
   Archestra agent ID, the harnesses and each one's access, the Inference API
   key when a harness uses it, optional Reporting API key. **Create
   connection**. Harnesses on the connection key without models are offered
   every suitable model, the cheapest as default.
2. **Edit** > **Discover models**, tick models per harness, pick defaults,
   **Save changes**.
3. In **Test**, choose the default of each harness and **Send test**. For Claude, a failed Anthropic Messages
   test means the gateway does not serve Anthropic Messages for this key and
   model (Archestra: map an Anthropic provider to the key).
4. Open the project's settings > Connections and bind the connection per harness.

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
- Access modes (capability matrix, validation, optional connection key, keys per
  harness with isolation and masking, credential reply per mode and family,
  Copilot SDK and CLI on a personal chat key, sweep, discovery and tests per
  family, refusal visibility): `tests/server/routes/test_fork_connection_access.py`.
- Compatibility with the first own-login version (`own_login`, gateway-wide
  passthrough keys, stored subscription connections, Codex delivery):
  `tests/server/routes/test_fork_passthrough_keys.py`.
- Form flow: `web/src/components/connections/connections.test.tsx`,
  `web/src/components/connections/connectionAccess.test.tsx` (Access block,
  keys, usage reporting, models per harness, Your keys),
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
- A session refuses to start with "you have no passthrough key for
  `<gateway>`" or "you have no personal chat key for `<gateway>`": the
  connection runs that harness on own login or on personal chat keys. The
  session owner adds their own key for that harness under Settings > Connections
  > Your keys; the connection's key and other people's keys are never used
  instead.
- A session on a personal chat key answers 401 or 403 from the gateway: the
  person's key has no provider or subscription mapped for that harness's
  models. Map it in the gateway, then test as that harness in the form.
- A harness on own login or personal keys has no models and its default model
  is not served: list model names for it by hand in the connection, or discover
  them with your own personal chat key for that harness.
- Codex on own login answers 401 from the gateway: Codex has no login on that
  host (`codex login`), or Archestra rejected the passthrough key.
- A Claude test on Archestra fails with `not_served` or an auth error: the key
  has no Anthropic provider mapped. Claude calls `<root>/v1/anthropic`, not the
  model router.
