// Search entries for the fork's own settings: harness versions, the central settings and the model
// connections. Each shows only while the server feature that renders it is on.

import { BACKEND_LABELS, FAMILY_LABELS } from "@/lib/connectionsApi";
import {
  INFERENCE_KEY_LABEL,
  MODEL_API_LABELS,
  PASSTHROUGH_KEY_LABEL,
  REPORTING_KEY_LABEL,
} from "@/lib/connectionsForm";
import {
  CENTRAL_SETTING_HOST_FILTER_LABELS,
  CENTRAL_SETTING_MODE_LABELS,
  type CentralSetting,
} from "@/lib/forkCentralSettings";

import type { ForkSettingsFeatures } from "../useForkSettingsFeatures";
import { harnessEntryFamily } from "./forkHarnessMembers";
import { harnessName, NATIVE_HARNESS_IDS } from "./harnesses";
import {
  type SettingsAvailability,
  type SettingsEntry,
  settingsEntry,
  settingsEntryFamily,
} from "./types";

function whileOn(feature: keyof ForkSettingsFeatures) {
  return (availability: SettingsAvailability) => availability.forkFeatures?.[feature] === true;
}

/** The Harnesses page's check for newer versions, beside the machine it asks. */
export const HARNESS_UPDATE_CHECK_ENTRY = settingsEntry({
  id: "harness-update-check",
  section: "harnesses",
  label: "Check for updates",
  description: "Look up the latest version of every harness installed on a host.",
  keywords: ["harness", "version", "upgrade", "latest"],
  parts: { check: "Check for updates", retry: "Try again" },
  nameAlternatives: { check: { checking: "Checking for updates" } },
  // Only after a load or a check failed.
  presence: { retry: { states: ["failed to load"] } },
  available: whileOn("harnessVersions"),
});

/** The version line of each harness's card, which stands in for it on a machine without one. */
export const HARNESS_VERSION_ENTRIES = harnessEntryFamily({
  key: "harness-versions",
  members: NATIVE_HARNESS_IDS,
  build: (harness) => {
    const name = harnessName(harness);
    return settingsEntry({
      id: `harness-${harness}-version`,
      section: "harnesses",
      label: `${name} version`,
      description: `The ${name} version installed on a host, and updating it.`,
      keywords: ["harness", "update", "upgrade", "latest"],
      parts: {
        installed: "Installed version",
        status: "Version status",
        update: "Update",
        updateAnyway: "Update anyway",
      },
      nameTemplates: {
        installed: { before: "Installed " },
        status: { before: "Needs ", variants: { newer: { before: "", after: " available" } } },
        update: { before: "Update ", variants: { updating: { before: "Updating " } } },
      },
      presence: {
        status: { states: ["outdated"] },
        update: { states: ["can be updated"] },
        updateAnyway: { states: ["sessions running"] },
      },
      revealedBy: `harness-${harness}`,
      available: whileOn("harnessVersions"),
    });
  },
});

export type HarnessVersionEntry = ReturnType<typeof HARNESS_VERSION_ENTRIES.entry>;

/** "+N more" on each Copilot harness's account line: every GitHub account of the machine. */
export const COPILOT_ACCOUNTS_ENTRIES = harnessEntryFamily({
  key: "copilot-accounts",
  members: ["copilot-native", "copilot", "acp:copilot-cli"] as const,
  build: (harness) => {
    const name = harnessName(harness);
    return settingsEntry({
      id: `harness-${harness}-accounts`,
      section: "harnesses",
      label: `${name} accounts`,
      description: `The GitHub accounts ${name} finds on a host, and which one it uses.`,
      keywords: ["harness", "github", "sign-in", "account"],
      parts: { all: "All accounts" },
      nameTemplates: {
        all: {
          before: "+",
          after: " more accounts",
          variants: { one: { before: "+", after: " more account" } },
        },
      },
      presence: { all: { states: ["several accounts"] } },
      revealedBy: `harness-${harness}`,
    });
  },
});

export type CopilotAccountsEntry = ReturnType<typeof COPILOT_ACCOUNTS_ENTRIES.entry>;

/** The Admin page's group of central settings; stands in for a setting this server doesn't offer. */
export const CENTRAL_SETTINGS_ENTRY = settingsEntry({
  id: "central-settings",
  section: "admin",
  label: "Central settings",
  description: "Set once for every host and agent.",
  keywords: ["enforce", "policy", "hosts", "server"],
  parts: { retry: "Try again" },
  presence: { retry: { states: ["loading failed"] } },
  available: whileOn("centralSettings"),
});

/** What people knew a renamed setting by, so search still finds it. */
const FORMER_WORDS: Readonly<Record<string, string[]>> = {
  outbound_privacy: ["telemetry", "self-update traffic"],
  acp_policy_all_tools: ["Copilot ACP tool calls to policies", "tool-call policies"],
  azure_devops_server: ["on-premises"],
  credentials_fail_closed: ["Fail closed on unreadable credentials", "inherited key"],
  request_secret: ["request_secret"],
};

type CentralSettingText = Pick<CentralSetting, "name" | "title" | "description" | "value_type">;

function buildCentralSettingEntry({ name, title, description, value_type }: CentralSettingText) {
  return settingsEntry({
    id: `central-setting-${name}`,
    section: "admin",
    label: title,
    description,
    keywords: ["central settings", "enforce", "hosts", ...(FORMER_WORDS[name] ?? [])],
    parts: {
      mode: `${title} mode`,
      value: value_type === "string_list" ? `${title} entries` : title,
      save: "Save",
      hosts: "Show hosts",
      search: "Search hosts by name",
      status: "Host status",
      previous: "Previous",
      next: "Next",
    },
    partChoices: {
      mode: Object.values(CENTRAL_SETTING_MODE_LABELS),
      status: Object.values(CENTRAL_SETTING_HOST_FILTER_LABELS),
    },
    choiceTemplates: {
      status: Object.fromEntries(
        Object.values(CENTRAL_SETTING_HOST_FILTER_LABELS).map((label) => [
          label,
          { before: `${label} `, count: true as const },
        ]),
      ),
    },
    nameTemplates: { hosts: { before: "Show hosts (", after: ")" } },
    presence: {
      // A setting pinned by the server's configuration is shown, not edited.
      mode: { states: ["editable"] },
      value: { states: ["takes a value"] },
      save: { states: ["editable"] },
      search: { overlay: "hosts", states: ["long host list"] },
      status: { overlay: "hosts", states: ["long host list"] },
      previous: { overlay: "hosts", states: ["several pages of hosts"] },
      next: { overlay: "hosts", states: ["several pages of hosts"] },
    },
    overlays: { value: {}, hosts: {} },
    revealedBy: "central-settings",
    available: whileOn("centralSettings"),
  });
}

export type CentralSettingEntry = ReturnType<typeof buildCentralSettingEntry>;

/** The central settings the server registers, as it titles them, by name. */
const CENTRAL_SETTINGS = {
  outbound_privacy: {
    title: "Outbound privacy",
    value_type: "bool",
    description:
      "Turns off usage reporting by Omnigent, Claude Code, Codex and GitHub Copilot, and " +
      "Omnigent's own update checks.",
  },
  acp_policy_all_tools: {
    title: "Check all Copilot ACP tool calls",
    value_type: "bool",
    description:
      "Policies check every tool call of Copilot ACP, not only those it asks you to approve.",
  },
  azure_devops_server: {
    title: "Azure DevOps Server hosts",
    value_type: "string_list",
    description:
      "Your organization's own Azure DevOps Server addresses. They are added to each host's own list.",
  },
  credentials_fail_closed: {
    title: "Block sessions when a stored key can't be read",
    value_type: "bool",
    description:
      "A Cursor, GitHub Copilot or Antigravity session doesn't start when its stored key can't " +
      "be read. Otherwise it could run on another key.",
  },
  request_secret: {
    title: "Secret request tool",
    value_type: "bool",
    description:
      "Let agents ask you for a secret in a hidden field. The value is kept in a file until the " +
      "agent stops; other programs under the same account can read it.",
  },
  claude_auto_compact_window: {
    title: "Claude auto-compact after",
    value_type: "number",
    description:
      "Claude conversations are summarized when they reach this many tokens. A lower number uses " +
      "fewer tokens in long conversations.",
  },
  claude_client_label: {
    title: "Claude client label",
    value_type: "text",
    description:
      "The app name that Claude SDK sessions send to Anthropic. It is sent only with a Claude " +
      "subscription sign-in. If Claude Code's own settings name an app, that name is sent.",
  },
} as const satisfies Record<string, Omit<CentralSettingText, "name">>;

export const CENTRAL_SETTING_ENTRIES = settingsEntryFamily({
  key: "central-settings",
  members: Object.keys(CENTRAL_SETTINGS) as (keyof typeof CENTRAL_SETTINGS)[],
  build: (name): CentralSettingEntry =>
    buildCentralSettingEntry({ name, ...CENTRAL_SETTINGS[name] }),
});

// Kept across renders: revealing a searched row runs again for a new entry object.
const unlistedSettings = new Map<string, CentralSettingEntry>();

/**
 * The entry a central setting's row renders with: the catalog's, or for a setting this build
 * doesn't know, or knows by another title, one made from what the server calls it.
 */
export function centralSettingEntry(setting: CentralSettingText): CentralSettingEntry {
  const { name, title, description, value_type } = setting;
  const listed = CENTRAL_SETTING_ENTRIES.members.find((member) => member === name);
  if (listed && CENTRAL_SETTINGS[listed].title === title) {
    return CENTRAL_SETTING_ENTRIES.entry(listed);
  }
  const key = JSON.stringify([name, title, description, value_type]);
  let entry = unlistedSettings.get(key);
  if (!entry) {
    entry = buildCentralSettingEntry({ name, title, description, value_type });
    unlistedSettings.set(key, entry);
  }
  return entry;
}

/** A part that shows for every connection while its form is open. */
const FORM = { states: ["editing"] } as const;

/** Settings > Model connections: the list, and the form that creates or edits a connection. */
export const MODEL_CONNECTIONS_ENTRY = settingsEntry({
  id: "model-connections",
  section: "harnesses",
  path: "/settings/connections",
  label: "Model connections",
  description:
    "Gateways that projects can use for their models. The usage of a project’s sessions is booked on the connection you choose for it.",
  keywords: [
    "gateway",
    "managed connection",
    "bind",
    "provider",
    "api key",
    "litellm",
    "archestra",
    "passthrough",
    "cost",
    "usage",
    "billing",
    "project",
  ],
  parts: {
    new: "New connection",
    retry: "Try again",
    name: "Name",
    backend: "Backend",
    url: "Gateway URL",
    route: "Route",
    agent: "Agent ID (optional)",
    harnesses: "Harnesses",
    limit: "Limit a harness to selected models",
    shared: "Shared with everyone",
    passthroughFor: "Use a passthrough key for",
    passthroughKey: PASSTHROUGH_KEY_LABEL,
    apiKey: INFERENCE_KEY_LABEL,
    reporting: "Model details key (optional)",
    budgetKey: REPORTING_KEY_LABEL,
    replaceKey: "Replace key",
    removeKey: "Remove key",
    discover: "Discover models",
    modelUse: "Harness uses a model",
    modelDefault: "Harness default model",
    modelId: "Model ID",
    addModel: "Add model",
    testModel: "Model to test",
    testApi: "API to test",
    sendTest: "Send test",
    cancel: "Cancel",
    save: "Save changes",
  },
  partChoices: {
    backend: Object.values(BACKEND_LABELS),
    harnesses: Object.values(FAMILY_LABELS),
    passthroughFor: Object.values(FAMILY_LABELS),
    testApi: Object.values(MODEL_API_LABELS),
  },
  nameAlternatives: {
    removeKey: { keep: "Keep key" },
    save: { create: "Create connection" },
  },
  nameTemplates: {
    limit: { before: "Limit ", after: " to selected models" },
    // The stored key's mask, which the disclosure shows beside its name.
    reporting: { before: `Model details key (optional) ${REPORTING_KEY_LABEL} ` },
    modelUse: {
      before: "Harness uses ",
      variants: {
        claude: { before: `${FAMILY_LABELS.claude} uses ` },
        codex: { before: `${FAMILY_LABELS.codex} uses ` },
        copilot: { before: `${FAMILY_LABELS.copilot} uses ` },
      },
    },
    modelDefault: {
      before: "Harness default ",
      variants: {
        claude: { before: `${FAMILY_LABELS.claude} default ` },
        codex: { before: `${FAMILY_LABELS.codex} default ` },
        copilot: { before: `${FAMILY_LABELS.copilot} default ` },
      },
    },
  },
  // The form replaces the list, so search leads to the button that opens it.
  reachedBy: {
    name: "new",
    backend: "new",
    url: "new",
    route: "new",
    agent: "new",
    harnesses: "new",
    limit: "new",
    shared: "new",
    passthroughFor: "new",
    passthroughKey: "new",
    apiKey: "new",
    reporting: "new",
    budgetKey: "new",
    replaceKey: "new",
    removeKey: "new",
    discover: "new",
    modelUse: "new",
    modelDefault: "new",
    modelId: "new",
    addModel: "new",
    testModel: "new",
    testApi: "new",
    sendTest: "new",
    cancel: "new",
    save: "new",
  },
  presence: {
    retry: { states: ["loading failed"] },
    name: FORM,
    backend: FORM,
    url: FORM,
    route: FORM,
    agent: { states: ["editing an Archestra connection"] },
    harnesses: FORM,
    limit: { states: ["a harness uses the inference key"] },
    shared: { states: ["creating as an admin"] },
    passthroughFor: { states: ["passthrough offered"] },
    passthroughKey: { states: ["entering the passthrough key"] },
    apiKey: { states: ["entering the inference key"] },
    reporting: { states: ["reporting key offered"] },
    budgetKey: { states: ["entering the reporting key"] },
    replaceKey: { states: ["a key is stored"] },
    removeKey: { states: ["an optional key is stored"] },
    discover: { states: ["a harness uses the inference key"] },
    modelUse: { states: ["models listed"] },
    modelDefault: { states: ["a harness uses a listed model"] },
    modelId: FORM,
    addModel: FORM,
    testModel: { states: ["a harness uses the inference key"] },
    testApi: { states: ["a harness uses the inference key"] },
    sendTest: { states: ["a harness uses the inference key"] },
    cancel: FORM,
    save: FORM,
  },
  overlays: {
    backend: {},
    harnesses: {},
    passthroughFor: {},
    testModel: { runtimeChoices: {} },
    testApi: {},
  },
  regions: {
    connections: {
      rowActions: { edit: "Edit", delete: "Delete" },
      rowOverlays: {
        delete: { rowActions: { cancel: "Cancel", confirm: "Delete connection" } },
      },
    },
  },
  focus: "new",
  available: whileOn("modelConnections"),
});

const ACP_FORM = { overlay: "manage", states: ["adding or changing"] } as const;

/** The Harnesses page's dialog that adds, changes and deletes a host's ACP agents. */
export const ACP_AGENTS_ENTRY = settingsEntry({
  id: "acp-agents",
  section: "harnesses",
  label: "ACP agents",
  description: "Add, change and delete the ACP agents of a host.",
  keywords: ["acp", "agent", "custom", "command", "harness"],
  parts: {
    manage: "Manage ACP agents",
    add: "Add agent",
    name: "Name",
    command: "Command",
    model: "Model (optional)",
    variables: "Environment variables (optional)",
    cancel: "Cancel",
    save: "Save",
    confirmDelete: "Delete agent",
    keepEditing: "Keep editing",
    discard: "Discard changes",
  },
  presence: {
    add: { overlay: "manage" },
    keepEditing: { overlay: "manage", states: ["closing a changed form"] },
    discard: { overlay: "manage", states: ["closing a changed form"] },
    name: ACP_FORM,
    command: ACP_FORM,
    model: ACP_FORM,
    variables: ACP_FORM,
    cancel: { overlay: "manage", states: ["adding, changing or deleting"] },
    save: ACP_FORM,
    confirmDelete: { overlay: "manage", states: ["deleting"] },
  },
  overlays: { manage: {} },
  regions: { agents: { rowActions: { edit: "Edit", delete: "Delete" } } },
  focus: "manage",
  revealedBy: "harnesses",
  available: whileOn("harnessVersions"),
});

/** Every entry of the fork's own settings, for the search index. */
export const FORK_SETTINGS: readonly SettingsEntry[] = [
  HARNESS_UPDATE_CHECK_ENTRY,
  ...HARNESS_VERSION_ENTRIES.entries,
  ...COPILOT_ACCOUNTS_ENTRIES.entries,
  CENTRAL_SETTINGS_ENTRY,
  ...CENTRAL_SETTING_ENTRIES.entries,
  MODEL_CONNECTIONS_ENTRY,
  ACP_AGENTS_ENTRY,
];
