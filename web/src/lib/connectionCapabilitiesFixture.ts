// Test fixture: the access matrix as the server returns it from /v1/connection-capabilities
// (ACCESS_CAPABILITIES in omnigent/gateway_models.py).

import type { ConnectionCapabilities } from "./connectionsApi";

export const SERVER_CAPABILITIES: ConnectionCapabilities = {
  families: [
    { id: "claude", label: "Claude" },
    { id: "codex", label: "Codex" },
    { id: "copilot", label: "Copilot" },
  ],
  modes: ["connection_key", "own_login", "personal_key"],
  key_kinds: { own_login: "passthrough", personal_key: "personal_chat" },
  backends: {
    generic: {
      claude: ["connection_key"],
      codex: ["connection_key"],
      copilot: ["connection_key"],
    },
    litellm: {
      claude: ["connection_key", "personal_key"],
      codex: ["connection_key", "personal_key"],
      copilot: ["connection_key", "personal_key"],
    },
    archestra: {
      claude: ["connection_key", "own_login", "personal_key"],
      codex: ["connection_key", "own_login", "personal_key"],
      copilot: ["connection_key", "personal_key"],
    },
  },
};
