import { isCopilotAccountHarness } from "./forkCopilotAccount";
import { nativeCodingAgentForHarness, WRAPPER_LABEL_KEY } from "./nativeCodingAgents";

/** Marks the row of a sub-agent that runs inside an ACP agent's or Copilot's own session. */
export const ACP_SUBAGENT_ID_LABEL_KEY = "omnigent.acp.subagent_id";

const UNATTENDED_HARNESS_LABEL_KEY = "omnigent.unattended_harness";

/**
 * A session's wrapper label. The server puts none on an ACP or Copilot sub-agent, whose
 * `harness` is its parent's; for a native parent that names the sub-agent wrapper.
 */
export function sessionWrapperLabel(
  labels: Record<string, string | null> | null | undefined,
  harness: string | null | undefined,
): string | null {
  const wrapper = labels?.[WRAPPER_LABEL_KEY];
  if (wrapper || !labels?.[ACP_SUBAGENT_ID_LABEL_KEY]) return wrapper ?? null;
  return nativeCodingAgentForHarness(harness)?.subagentWrapperLabel ?? null;
}

type LabelSource =
  | {
      labels?: Record<string, string | null> | null;
      harness?: string | null;
      kind?: string | null;
      parentSessionId?: string | null;
      parent_session_id?: string | null;
    }
  | null
  | undefined;

/**
 * Structural read-only reason for mirrored Copilot / ACP sub-agent rows.
 *
 * Neither Copilot native nor Copilot SDK can deliver a web message to a
 * mirrored sub-agent child, so its view is read-only like Claude Code's.
 */
export function readOnlyReasonForForkSubagent(
  activeSession: LabelSource,
  activeConv: LabelSource,
): string | null {
  const kind = activeSession?.kind ?? activeConv?.kind;
  if (kind != null && kind !== "sub_agent") return null;
  if (kind == null) {
    const hasParentField =
      (activeSession != null &&
        ("parentSessionId" in activeSession || "parent_session_id" in activeSession)) ||
      (activeConv != null &&
        ("parentSessionId" in activeConv || "parent_session_id" in activeConv));
    const parentId =
      activeSession?.parentSessionId ??
      activeSession?.parent_session_id ??
      activeConv?.parentSessionId ??
      activeConv?.parent_session_id;
    if (hasParentField && !parentId) return null;
  }
  const acpSubagentId =
    activeSession?.labels?.[ACP_SUBAGENT_ID_LABEL_KEY] ??
    activeConv?.labels?.[ACP_SUBAGENT_ID_LABEL_KEY];
  if (!acpSubagentId) return null;
  const harness =
    activeSession?.labels?.[UNATTENDED_HARNESS_LABEL_KEY] ??
    activeConv?.labels?.[UNATTENDED_HARNESS_LABEL_KEY] ??
    activeSession?.harness ??
    activeConv?.harness;
  if (harness && isCopilotAccountHarness(harness)) {
    return "GitHub Copilot sub-agents are read-only";
  }
  return null;
}
