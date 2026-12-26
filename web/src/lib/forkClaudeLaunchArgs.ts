import { CLAUDE_NATIVE_DEFAULT_PERMISSION_MODE } from "@/lib/claudePermissionMode";

// The server keeps approval itself for a Factory role and refuses any flag sent with its fork.
const FACTORY_ROLE_LABELS = ["omnigent.project_identity_id", "omnigent.role_approval_required"];

/**
 * The launch args the fork dialog sends for Claude Code's permission picker, or `undefined` to
 * leave them to the server. Manual goes even untouched: without the flag Claude Code starts in
 * its own default.
 */
export function claudeForkLaunchArgs(
  mode: string,
  picked: boolean,
  source: { labels?: Record<string, string | null> | null } | null | undefined,
): string[] | undefined {
  const manual = mode === CLAUDE_NATIVE_DEFAULT_PERMISSION_MODE;
  if (manual && FACTORY_ROLE_LABELS.some((label) => label in (source?.labels ?? {}))) {
    return picked ? [] : undefined;
  }
  return manual || picked ? ["--permission-mode", mode] : undefined;
}
