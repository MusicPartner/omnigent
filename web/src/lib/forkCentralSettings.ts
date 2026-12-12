/**
 * Central settings: operator-owned values that every host and agent applies. Types and pure
 * helpers for the `/v1/central-settings` contract; the fetch hooks live in hooks/forkCentralSettings.ts.
 */

export type CentralSettingMode = "host_decides" | "enforced";

export interface CentralSettingHost {
  host_id: string;
  name: string;
  status: "applies" | "unsupported";
}

interface CentralSettingFields {
  name: string;
  title: string;
  description: string;
  modes: CentralSettingMode[];
  mode: CentralSettingMode;
  pinned: boolean;
  pinned_reason: string | null;
  applies: "new_sessions" | "now";
  stricter_locally: boolean;
  hosts: CentralSettingHost[];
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

export function centralSettingDirty(setting: CentralSetting, draft: CentralSettingDraft): boolean {
  const saved = centralSettingDraft(setting);
  return (
    draft.mode !== saved.mode ||
    draft.boolValue !== saved.boolValue ||
    draft.listText !== saved.listText
  );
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

function errorMessageFromBody(body: unknown): string | undefined {
  if (typeof body !== "object" || body === null) return undefined;
  if ("detail" in body && typeof body.detail === "string") return body.detail;
  const error = "error" in body ? body.error : undefined;
  if (typeof error === "object" && error !== null && "message" in error) {
    return typeof error.message === "string" ? error.message : undefined;
  }
  return undefined;
}
