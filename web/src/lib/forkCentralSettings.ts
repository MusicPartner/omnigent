/**
 * Central settings: operator-owned values that every host and agent applies. Types and pure
 * helpers for the `/v1/central-settings` contract; the fetch hooks live in hooks/forkCentralSettings.ts.
 */

export type CentralSettingMode = "host_decides" | "enforced";

export type CentralSettingHostStatus = "applies" | "unsupported";

/** One connected host that a setting's page lists: applying, or not and why. */
export interface CentralSettingHost {
  host_id: string;
  name: string;
  status: CentralSettingHostStatus;
  reason: string | null;
}

/** The counts for every connected host, and the first few that cannot apply the setting. */
export interface CentralSettingHostSummary {
  total: number;
  applies: number;
  unsupported: number;
  exceptions: CentralSettingHost[];
  exceptions_total: number;
}

interface CentralSettingFields {
  name: string;
  title: string;
  description: string;
  modes: CentralSettingMode[];
  mode: CentralSettingMode;
  pinned: boolean;
  /** Where a pin comes from, e.g. "Set by the server configuration"; null when not pinned. */
  pinned_source: string | null;
  /** The config key or environment variable holding the pin, shown as code; null when not pinned. */
  pinned_key: string | null;
  /** Why the enforced value is not used, as a sentence to show; null when it is used. */
  refusal?: string | null;
  applies: "new_sessions" | "now";
  stricter_locally: boolean;
  host_summary: CentralSettingHostSummary;
}

/** The status filter of the full host list; `all` matches every host. */
export type CentralSettingHostFilter = "all" | CentralSettingHostStatus;

/** One page of `GET /v1/central-settings/{name}/hosts`. */
export interface CentralSettingHostPage {
  name: string;
  total: number;
  offset: number;
  limit: number;
  hosts: CentralSettingHost[];
}

/** What the full host list asks for: a status filter, a name filter and one page. */
export interface CentralSettingHostQuery {
  name: string;
  status: CentralSettingHostFilter;
  query: string;
  offset: number;
  limit: number;
}

/** Rows per page of the full host list; the server's default. */
export const CENTRAL_SETTING_HOST_PAGE_SIZE = 50;

/** The host dialog shows its search and status filter only above this many hosts. */
export const CENTRAL_SETTING_HOST_SEARCH_LIMIT = 10;

export const CENTRAL_SETTING_HOST_FILTER_LABELS: Record<CentralSettingHostFilter, string> = {
  all: "All",
  applies: "Applies",
  unsupported: "Cannot apply",
};

/** The number of hosts a filter segment holds, from the setting's host counts. */
export function centralSettingHostFilterCount(
  summary: CentralSettingHostSummary,
  filter: CentralSettingHostFilter,
): number {
  if (filter === "all") return summary.total;
  return filter === "applies" ? summary.applies : summary.unsupported;
}

/**
 * One setting from `GET /v1/central-settings`; `value` has the type `value_type` names.
 * `allowed_values` null means any value of the type; a bool `[true]` means Enforced is on only.
 */
export type CentralSetting = CentralSettingFields &
  (
    | { value_type: "bool"; value: boolean; allowed_values: boolean[] | null }
    | { value_type: "string_list"; value: string[]; allowed_values: string[] | null }
    | {
        value_type: "number";
        value: number;
        allowed_values: number[] | null;
        minimum: number | null;
        maximum: number | null;
        unit: string | null;
      }
    | { value_type: "text"; value: string; allowed_values: string[] | null; max_length: number }
  );

const VALUE_TYPES: CentralSetting["value_type"][] = ["bool", "string_list", "number", "text"];

/** The list request. It names the types this page shows, so the server leaves out newer ones. */
export const CENTRAL_SETTINGS_PATH = `/v1/central-settings?${new URLSearchParams(
  VALUE_TYPES.map((type) => ["value_type", type]),
).toString()}`;

/** Body of `PUT /v1/central-settings/{name}`. */
export interface CentralSettingUpdate {
  mode: CentralSettingMode;
  value: CentralSetting["value"];
}

/** Unsaved edits to one row. `text` holds a number, a text or list entries, one per line. */
export interface CentralSettingDraft {
  mode: CentralSettingMode;
  boolValue: boolean;
  text: string;
}

/** Shown in place of a number or text while hosts decide; the value is then only a suggestion. */
export const CENTRAL_SETTING_NOT_ENFORCED_TEXT =
  "Nothing is enforced. Each host uses its own value.";

export const CENTRAL_SETTING_MODE_LABELS: Record<CentralSettingMode, string> = {
  host_decides: "Host decides",
  enforced: "Enforced",
};

const STATUS_FALLBACK_MESSAGES: Partial<Record<number, string>> = {
  403: "Only administrators can change central settings.",
  404: "This setting is not available on this server.",
  409: "This setting is pinned by the server configuration.",
  422: "The value is not valid for this setting.",
};

export function centralSettingDraft(setting: CentralSetting): CentralSettingDraft {
  return {
    mode: setting.mode,
    boolValue: setting.value_type === "bool" ? setting.value : false,
    text: setting.value_type === "string_list" ? setting.value.join("\n") : String(setting.value),
  };
}

/** Entries from list text: one per line, trimmed, blank lines dropped. */
export function parseCentralSettingListText(text: string): string[] {
  return text
    .split("\n")
    .map((line) => line.trim())
    .filter((line) => line.length > 0);
}

/** A bool setting that Enforced can only turn on: `allowed_values` is exactly `[true]`. */
export function centralSettingForcesOn(setting: CentralSetting, mode: CentralSettingMode): boolean {
  const allowed = setting.allowed_values;
  return (
    setting.value_type === "bool" &&
    mode === "enforced" &&
    allowed !== null &&
    allowed.length === 1 &&
    allowed[0] === true
  );
}

/** The value a draft saves. Text that is not a whole number goes as typed; the server says why not. */
function draftValue(setting: CentralSetting, draft: CentralSettingDraft): CentralSetting["value"] {
  if (setting.value_type === "bool") {
    return centralSettingForcesOn(setting, draft.mode) || draft.boolValue;
  }
  if (setting.value_type === "string_list") return parseCentralSettingListText(draft.text);
  // The field is hidden while hosts decide, so its text is not saved.
  if (draft.mode === "host_decides") return setting.value;
  const text = draft.text.trim();
  return setting.value_type === "number" && /^-?\d+$/.test(text) ? Number(text) : text;
}

export function centralSettingUpdate(
  setting: CentralSetting,
  draft: CentralSettingDraft,
): CentralSettingUpdate {
  return { mode: draft.mode, value: draftValue(setting, draft) };
}

/** Whether saving the draft would change the setting; compares the values, not the typed text. */
export function centralSettingDirty(setting: CentralSetting, draft: CentralSettingDraft): boolean {
  return (
    draft.mode !== setting.mode ||
    JSON.stringify(draftValue(setting, draft)) !== JSON.stringify(setting.value)
  );
}

/** Whether a number or text setting has no value in force, so the page shows none. */
export function centralSettingValueHidden(
  setting: CentralSetting,
  mode: CentralSettingMode,
): boolean {
  return (
    mode === "host_decides" && (setting.value_type === "number" || setting.value_type === "text")
  );
}

/** The saved value for display: "On", "a, b" or "200,000 tokens". */
export function centralSettingValueText(setting: CentralSetting): string {
  if (centralSettingValueHidden(setting, setting.mode)) return CENTRAL_SETTING_NOT_ENFORCED_TEXT;
  switch (setting.value_type) {
    case "bool":
      return setting.value ? "On" : "Off";
    case "string_list":
      return setting.value.length > 0 ? setting.value.join(", ") : "None";
    case "number":
      return [formatNumber(setting.value), setting.unit].filter(Boolean).join(" ");
    case "text":
      return setting.value;
  }
}

/** The unit and limits beside a number field: "tokens, at least 100,000". */
export function centralSettingNumberHint(
  setting: Extract<CentralSetting, { value_type: "number" }>,
): string {
  const { unit, minimum, maximum } = setting;
  return [
    unit,
    minimum !== null && `at least ${formatNumber(minimum)}`,
    maximum !== null && `at most ${formatNumber(maximum)}`,
  ]
    .filter(Boolean)
    .join(", ");
}

function formatNumber(value: number): string {
  return value.toLocaleString("en-US");
}

/** Identifies a row's server state. A change remounts the row so its draft follows the server. */
export function centralSettingStateKey(setting: CentralSetting): string {
  return JSON.stringify([setting.name, setting.mode, setting.value]);
}

/** Replace one setting with the server's response to a save. */
export function withSavedCentralSetting(
  settings: CentralSetting[],
  saved: CentralSetting,
): CentralSetting[] {
  return settings.map((setting) => (setting.name === saved.name ? saved : setting));
}

/** The server's message when it sends one, else a message for the HTTP status. */
export function centralSettingErrorMessage(status: number, body: unknown): string {
  return (
    errorMessageFromBody(body) ??
    STATUS_FALLBACK_MESSAGES[status] ??
    `Could not save the setting (HTTP ${status}).`
  );
}

/** The count under a setting: "Applies on all 100 hosts", or how many hosts cannot apply it. */
export function centralSettingHostSummaryText(summary: CentralSettingHostSummary): string {
  const { total, unsupported } = summary;
  if (total === 0) return "No hosts connected";
  if (unsupported > 0) {
    return `${unsupported} ${unsupported === 1 ? "host" : "hosts"} cannot apply this`;
  }
  return total === 1 ? "Applies on 1 host" : `Applies on all ${total} hosts`;
}

/** A host's name, or its id when the host has no name. */
export function centralSettingHostLabel(host: CentralSettingHost): string {
  return host.name || host.host_id;
}

/** When a saved change reaches sessions, after the host count. */
export function centralSettingTimingText(setting: CentralSetting): string {
  return setting.applies === "new_sessions"
    ? "takes effect when a session starts or is resumed"
    : "takes effect at once, in running sessions after a restart";
}

/** A host's reason for display: first letter capitalised, or a fallback when the host gave none. */
export function centralSettingReasonText(reason: string | null): string {
  if (!reason) return "No reason given";
  return reason.charAt(0).toUpperCase() + reason.slice(1);
}

/** The request path for one page of a setting's host list; the filters go in the query string. */
export function centralSettingHostsPath(query: CentralSettingHostQuery): string {
  const params = new URLSearchParams({
    status: query.status,
    q: query.query,
    offset: String(query.offset),
    limit: String(query.limit),
  });
  return `/v1/central-settings/${encodeURIComponent(query.name)}/hosts?${params.toString()}`;
}

/** "Showing 1–50 of 120" for the page shown, or "No hosts match" when nothing does. */
export function centralSettingHostRangeText(offset: number, shown: number, total: number): string {
  if (total === 0 || shown === 0) return "No hosts match";
  return `Showing ${offset + 1}–${offset + shown} of ${total}`;
}

function errorMessageFromBody(body: unknown): string | undefined {
  if (typeof body !== "object" || body === null) return undefined;
  if ("detail" in body && typeof body.detail === "string") return body.detail;
  const error = "error" in body ? body.error : undefined;
  if (typeof error === "object" && error !== null && "message" in error) {
    return typeof error.message === "string" ? error.message : undefined;
  }
  return undefined;
}
