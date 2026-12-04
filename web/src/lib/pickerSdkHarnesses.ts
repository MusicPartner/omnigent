/**
 * Fork feature (upstream candidate): SDK harnesses the server seeds as built-in picker agents.
 *
 * Copilot runs on an SDK harness with no native CLI entry, so the shared picker grouping would
 * file it under "Agents" next to composed agents; selecting it runs a harness, like Codex.
 */
import type { AvailableAgent } from "@/hooks/useAvailableAgents";

const PICKER_SDK_HARNESS_IDS = new Set<string>(["copilot"]);

/**
 * Whether a built-in agent runs one of {@link PICKER_SDK_HARNESS_IDS} and so belongs under
 * "Harnesses". The user's own agents stay under "Agents" whatever harness they use.
 *
 * @param agent - Agent to classify (only `harness` and `mine` are read).
 */
export function isPickerSdkHarnessAgent(
  agent: Pick<AvailableAgent, "harness" | "mine"> | null | undefined,
): boolean {
  return agent?.harness != null && !agent.mine && PICKER_SDK_HARNESS_IDS.has(agent.harness);
}
