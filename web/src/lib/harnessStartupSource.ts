import type { HarnessStartup } from "@/hooks/useHosts";

const COPILOT_SDK = "copilot";
const COPILOT_CLI_ACP = "acp:copilot-cli";

/**
 * The sentence that says where a host's launch command came from.
 *
 * The Copilot harnesses have their own sources: the SDK runtime comes from
 * `COPILOT_CLI_PATH` or the SDK's download, and the Copilot CLI comes from its
 * `acp.agents` entry. Other harnesses keep the native CLI wording.
 */
export function startupSourceText(
  harness: string,
  hostName: string,
  startup: HarnessStartup,
): string {
  if (harness === COPILOT_SDK) return copilotSdkSourceText(hostName, startup);
  if (harness === COPILOT_CLI_ACP) return copilotCliSourceText(hostName, startup);
  return {
    env: `From OMNIGENT_${harness.replace(/-native$/, "").toUpperCase()}_PATH on ${hostName}.`,
    config: `From harness.${harness} in ~/.omnigent/config.yaml on ${hostName}.`,
    default: `Default command on ${hostName}.`,
  }[startup.command_source];
}

// The host reports the SDK package name as the command while the SDK is not installed.
const COPILOT_SDK_PACKAGE = "microsoft-copilot-sdk";

/** Why a command has no resolved executable; the SDK's default runtime is resolved on first use. */
export function startupMissingExecutableText(harness: string, startup: HarnessStartup): string {
  if (harness === COPILOT_SDK && startup.command === COPILOT_SDK) {
    return "Resolved when the Copilot SDK starts its runtime.";
  }
  return "Executable not found.";
}

function copilotSdkSourceText(hostName: string, startup: HarnessStartup): string {
  if (startup.command_source === "env") return `From COPILOT_CLI_PATH on ${hostName}.`;
  if (startup.command === COPILOT_SDK_PACKAGE)
    return `Copilot SDK is not installed on ${hostName}.`;
  return `Default command on ${hostName}; the Copilot SDK downloads its runtime on first use.`;
}

function copilotCliSourceText(hostName: string, startup: HarnessStartup): string {
  if (startup.command_source === "config") {
    return `From the copilot-cli entry in acp.agents in ~/.omnigent/config.yaml on ${hostName}.`;
  }
  return `Default command on ${hostName}.`;
}
