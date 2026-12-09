/** Built-in SDK harness agents (such as Copilot) shown under "Harnesses", not "Agents". */
import type { AvailableAgent } from "@/hooks/useAvailableAgents";

const PICKER_SDK_HARNESS_IDS = new Set<string>(["copilot"]);

/** Whether a built-in agent runs one of {@link PICKER_SDK_HARNESS_IDS}. */
export function isPickerSdkHarnessAgent(
  agent: Pick<AvailableAgent, "harness" | "mine"> | null | undefined,
): boolean {
  return agent?.harness != null && !agent.mine && PICKER_SDK_HARNESS_IDS.has(agent.harness);
}
