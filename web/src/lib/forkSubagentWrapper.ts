import { nativeCodingAgentForHarness, WRAPPER_LABEL_KEY } from "./nativeCodingAgents";

/** Marks the row of a sub-agent that runs inside an ACP agent's or Copilot's own session. */
export const ACP_SUBAGENT_ID_LABEL_KEY = "omnigent.acp.subagent_id";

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
