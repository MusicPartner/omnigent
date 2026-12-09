# Managed connections (Windows fork)

A managed connection gives a project's sessions model access through a gateway
whose key stays on the server. It is behind the `project_connections` release
flag (default off). Settings > Connections creates and edits connections; a
project's settings bind one per harness (Claude, Codex, Copilot).

## Sub-features

- `save`: name, backend (`generic`, `litellm`, `archestra`), gateway URL, route,
  inference key, optional reporting key, and the harnesses it serves. Keys are
  write-only and shown masked.
- `discover`: **Discover models** lists what the gateway serves with the stored
  key. Each model shows its vendor family, wire API (Responses or Chat
  Completions), tools, vision and reasoning, and the harnesses it suits: Codex
  takes Responses models, Claude takes `claude-*` models, Copilot takes any
  model with a known API. Discovery reads metadata only.
- `select`: tick the models each harness may use and pick each harness's
  default. Save stores them in the connection's `models`. A rediscovery keeps
  the selection and drops models the gateway no longer lists, after a
  non-empty listing only.
- `test`: **Test** on a model sends one short prompt over the chosen API after a
  confirmation (it may cost tokens). For a Claude model the default is the
  Anthropic Messages call Claude Code makes, at `<gateway URL><route>/v1/messages`.
- `auto`: a harness the connection serves but no configured model covers gets
  a model picked on save (a small tier such as haiku, mini or luna, else the
  first suitable one), marked **auto**. A configured model for that harness
  replaces it. When the gateway cannot be reached the pick is retried when a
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
  session, and restarts the rest. The `PATCH` and `DELETE` responses carry `sessions`
  (`affected`, `restarted`, `stopped`, `kept_running`); the project connection routes carry
  `connection_sessions`.

## How to get to it (user POV)

- `settings`: Settings > Connections (`/settings/connections`).
- `project`: project settings > Connections, per harness.
- `api`: `POST /v1/managed-connections/{id}/discover` and
  `POST /v1/managed-connections/{id}/test` with
  `{"model", "api": "responses"|"chat"|"messages", "confirm": true}`.

### Configure a managed connection

Manual setup works; Discover lets you choose.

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
   route (for example `/v1/model-router` on Archestra or `/v1` on LiteLLM),
   inference key, harnesses. **Create**. Harnesses without models get an
   automatic one.
2. **Edit** > **Discover models**, tick models per harness, pick defaults, **Save**.
3. **Test** the default of each harness. For Claude, a failed Anthropic Messages
   test means Claude Code cannot use this route; use a route that serves the
   Anthropic API for a Claude connection.
4. Open the project's settings > Connections and bind the connection per harness.

## Driving it with the repro environment

Preconditions: a local stack with `project_connections` on, the credential cipher configured, and an
example gateway origin in `managed_connections.allowed_gateway_origins`; then follow the user steps above.
Unit coverage:

- Classification and per-harness defaults: `tests/test_gateway_models.py`.
- Discovery per backend, allow-list, redirects, model tests:
  `tests/test_gateway_discovery.py`.
- Automatic models, partial lists, failure fallback, explicit replacement:
  `tests/test_managed_connection_auto_models.py`.
- Routes and the release flag: `tests/server/routes/test_managed_connection_discovery_api.py`.
- Session restart and stop on key change, delete and unbind:
  `tests/server/routes/test_fork_connection_session_sweep.py`.
- Form flow: `web/src/components/connections/connections.test.tsx`,
  `web/src/lib/connectionsForm.test.ts`.

## Gotchas

When a turn fails:

- The connection row says "No automatic model for ...": the gateway was not
  reachable or not allowed when the pick ran; the harness used its own default
  model, which the gateway may not serve. Fix the gateway or allow-list, or
  choose models by hand.
- Test the model the session ran. `access` (403) means the key may not use that
  model; `not_served` (404) means the route does not serve that API; `auth`
  (401) means the key is wrong.
