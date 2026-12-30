// Tells a cut `content_preview` from a whole one; no field of the request says so.

import { createElement, type ReactNode } from "react";
import type { FileEditRequest } from "./types";
import { fileEditRequestFromWire } from "./toolEditDiff";

// The server's cap in code points; free text cut there carries no other trace.
const PREVIEW_CHARS = 1024;
// The `ToolName(` written ahead of a call's input; an ACP agent's own title can be any text.
const CALL_PREFIX = /^[\s\S]*?\((?=\{"|\[["[{])/;
// The start of a JSON object or list as the server writes it.
const JSON_START = /^(\{"|\[[["{])/;

/** Whether the server cut the preview, so the card shows only part of the request. */
export function previewWasCut(contentPreview: string): boolean {
  const text = contentPreview.trim();
  // The policy engine marks its own cuts.
  if (text.endsWith(" [truncated]")) return true;
  const call = JSON_START.test(text) ? null : CALL_PREFIX.exec(text);
  const body = call ? text.slice(call[0].length).replace(/\)$/, "") : text;
  if (!JSON_START.test(body)) return [...contentPreview].length === PREVIEW_CHARS;
  try {
    JSON.parse(body);
    return false;
  } catch {
    return true;
  }
}

/** What an approval card says beside a *shown* preview that the server cut; null for a whole one. */
export function previewCutNote(shown: string, contentPreview: string): ReactNode {
  if (!shown || !previewWasCut(contentPreview)) return null;
  return createElement(
    "span",
    { "data-testid": "approval-card-preview-cut", className: "text-muted-foreground" },
    "The request was cut off, so part of it isn't shown here.",
  );
}

/** The whole call of a request for a file edit or a shell command, when it came along. */
export function wholeCallOf(request: {
  file_edit?: unknown;
  tool_input?: unknown;
}): FileEditRequest | null {
  const input = request.tool_input as { command?: unknown } | null | undefined;
  return fileEditRequestFromWire(
    request.file_edit ?? (typeof input?.command === "string" ? request : null),
  );
}

/**
 * The preview to read a shell command from: the whole call, in the `Bash(...)` shape the
 * command reader takes, when the request carries an input with a command. Otherwise the
 * preview without the server's mark of a cut, which is not part of the command.
 */
export function wholeCallPreview(
  contentPreview: string,
  toolInput: Record<string, unknown> | undefined,
): string {
  return typeof toolInput?.command === "string"
    ? `Bash(${JSON.stringify(toolInput)})`
    : contentPreview.replace(/^(Bash\([\s\S]*) \[truncated\]$/, "$1");
}
