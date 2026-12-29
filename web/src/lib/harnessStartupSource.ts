import type { HarnessStartup } from "@/hooks/useHosts";

const COPILOT_CLI_ACP = "acp:copilot-cli";

/**
 * The sentence that says where a host's launch command came from.
 *
 * An ACP agent comes from its `acp.agents` entry. Other harnesses keep the native CLI wording.
 */
export function startupSourceText(
  harness: string,
  hostName: string,
  startup: HarnessStartup,
): string {
  if (harness.startsWith("acp:") && startup.command_source === "config") {
    return `From the config file on ${hostName}.`;
  }
  if (harness === COPILOT_CLI_ACP) return `Default command on ${hostName}.`;
  return {
    env: `From OMNIGENT_${harness.replace(/-native$/, "").toUpperCase()}_PATH on ${hostName}.`,
    config: `From harness.${harness} in ~/.omnigent/config.yaml on ${hostName}.`,
    default: `Default command on ${hostName}.`,
  }[startup.command_source];
}
