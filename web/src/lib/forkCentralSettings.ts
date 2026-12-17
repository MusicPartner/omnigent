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

/** At or below this many hosts, a setting names them inline and offers no "Show all" button. */
export const CENTRAL_SETTING_INLINE_HOST_LIMIT = 5;

/** The host dialog shows its search and status filter only above this many hosts. */
export const CENTRAL_SETTING_HOST_SEARCH_LIMIT = 10;

/** Host names listed after a reason before the rest are counted. */
export const CENTRAL_SETTING_NAME_PREVIEW_COUNT = 3;

/** The hosts of one reason that cannot apply a setting, for the reason's line under the setting. */
export interface CentralSettingHostGroup {
  reason: string;
  hosts: CentralSettingHost[];
}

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
  );

/** Body of `PUT /v1/central-settings/{name}`. */
export interface CentralSettingUpdate {
  mode: CentralSettingMode;
  value: boolean | string[];
}

/** Unsaved edits to one row. `listText` holds string-list entries, one per line. */
export interface CentralSettingDraft {
  mode: CentralSettingMode;
  boolValue: boolean;
  listText: string;
}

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
    listText: setting.value_type === "string_list" ? setting.value.join("\n") : "",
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

export function centralSettingUpdate(
  setting: CentralSetting,
  draft: CentralSettingDraft,
): CentralSettingUpdate {
  if (setting.value_type === "string_list") {
    return { mode: draft.mode, value: parseCentralSettingListText(draft.listText) };
  }
  const forcedOn = centralSettingForcesOn(setting, draft.mode);
  return { mode: draft.mode, value: forcedOn ? true : draft.boolValue };
}

/** Whether saving the draft would change the setting; list text compares by its parsed entries. */
export function centralSettingDirty(setting: CentralSetting, draft: CentralSettingDraft): boolean {
  if (draft.mode !== setting.mode) return true;
  if (setting.value_type === "string_list") {
    const entries = parseCentralSettingListText(draft.listText);
    return JSON.stringify(entries) !== JSON.stringify(setting.value);
  }
  return draft.boolValue !== setting.value;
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

/** The one-line count under a setting: "Applies on all 100 hosts", or the split when some cannot. */
export function centralSettingHostSummaryText(summary: CentralSettingHostSummary): string {
  const { total, applies, unsupported } = summary;
  const hosts = total === 1 ? "host" : "hosts";
  if (unsupported === 0) {
    return total === 1 ? "Applies on 1 host" : `Applies on all ${total} hosts`;
  }
  const parts = [`Applies on ${applies} of ${total} ${hosts}`];
  parts.push(`${unsupported} cannot apply`);
  return parts.join(" · ");
}

/** A host's name, or its id when the host has no name. */
export function centralSettingHostLabel(host: CentralSettingHost): string {
  return host.name || host.host_id;
}

/** "Applies on host-a, host-b" for the hosts that apply, or "Applies on no hosts". */
export function centralSettingInlineHostsText(applyingNames: string[]): string {
  return applyingNames.length === 0
    ? "Applies on no hosts"
    : `Applies on ${applyingNames.join(", ")}`;
}

/** A host's reason for display: first letter capitalised, or a fallback when the host gave none. */
export function centralSettingReasonText(reason: string | null): string {
  if (!reason) return "No reason given";
  return reason.charAt(0).toUpperCase() + reason.slice(1);
}

/** The hosts that cannot apply a setting, grouped by their reason; each group keeps host order. */
export function groupCentralSettingHostsByReason(
  hosts: CentralSettingHost[],
): CentralSettingHostGroup[] {
  const groups = new Map<string, CentralSettingHost[]>();
  for (const host of hosts) {
    if (host.status !== "unsupported") continue;
    const reason = centralSettingReasonText(host.reason);
    groups.set(reason, [...(groups.get(reason) ?? []), host]);
  }
  return [...groups].map(([reason, groupHosts]) => ({ reason, hosts: groupHosts }));
}

/** The first few names (or hosts) to show, and how many more there are. */
export function centralSettingHostNameParts<Item>(
  items: Item[],
  previewCount: number = CENTRAL_SETTING_NAME_PREVIEW_COUNT,
): { shown: Item[]; more: number } {
  const shown = items.slice(0, previewCount);
  return { shown, more: items.length - shown.length };
}

/** The separator before name `index` of `shown`: "and" before the last name when none are left over. */
export function centralSettingHostNameSeparator(
  index: number,
  shownCount: number,
  more: number,
): string {
  if (index === 0) return "";
  return index === shownCount - 1 && more === 0 ? " and " : ", ";
}

/** "a, b, c and 2 more", "a and b" or "a": the first few names, the rest counted. */
export function centralSettingHostNamesText(
  names: string[],
  previewCount: number = CENTRAL_SETTING_NAME_PREVIEW_COUNT,
): string {
  const { shown, more } = centralSettingHostNameParts(names, previewCount);
  const joined = shown
    .map((name, index) => centralSettingHostNameSeparator(index, shown.length, more) + name)
    .join("");
  return more > 0 ? `${joined} and ${more} more` : joined;
}

/** A group's reason without its closing full stop, for the line "hosts: reason". */
export function centralSettingGroupReasonText(group: CentralSettingHostGroup): string {
  return group.reason.endsWith(".") ? group.reason.slice(0, -1) : group.reason;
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
