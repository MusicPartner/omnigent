/** The host's own sentence on a harness it can't start, for New Chat and Settings. */
import type { ReactNode } from "react";

import { useHarnessReport } from "@/hooks/useHarnessReport";
import type { AvailableAgent } from "@/hooks/useAvailableAgents";
import type { Host } from "@/hooks/useHosts";
import { isCopilotAccountHarness } from "@/lib/forkCopilotAccount";
import { isExplained, refusalOf, reportRowFor } from "@/lib/harnessReport";
import { forkTextName } from "@/lib/forkHarnessNames";
import { harnessStatus } from "@/lib/harnessFix";
import { NOT_SUPPORTED_TEXT, notSupportedSentence } from "@/lib/forkUnavailableHarnesses";
import { nativeCodingAgentForAvailableAgent } from "@/lib/nativeCodingAgents";
import { harnessAccountKey } from "@/lib/nativeHarnessModes";

/** *sentence* of the host, with what it puts in backquotes shown as code. */
export function sentenceText(sentence: string): ReactNode {
  // The parts at odd places stood between backquotes.
  return sentence
    .split("`")
    .map((part, index) => (index % 2 ? <code key={part}>{part}</code> : part));
}

interface HarnessSentenceProps {
  harness: string | null | undefined;
  host: Host | null | undefined;
  /** What stands there without a sentence, as on an older host or server. */
  children?: ReactNode;
}

/** The host's sentence on *harness*, asked for only when its state there has one. */
export function useHarnessRefusal(
  harness: string | null | undefined,
  host: Host | null | undefined,
): string | null {
  const reason = harness && host ? harnessStatus(harness, host).reason : null;
  const explained = !!harness && isExplained(harness, reason);
  const report = useHarnessReport(host?.host_id ?? null, explained, false);
  if (!harness) return null;
  if (reason === "not-supported") return notSupportedSentence(harness, host);
  return refusalOf(harness, reason, reportRowFor(report.data?.harnesses ?? [], harness));
}

/** Which version was found, which is needed and what to do: `omni setup` says the same. */
export function HarnessSentence({ harness, host, children = null }: HarnessSentenceProps) {
  const refusal = useHarnessRefusal(harness, host);
  if (!host || !refusal) return children;
  return (
    <>
      On {host.name}: {sentenceText(refusal)}
    </>
  );
}

type UsualMessage = (
  agentName: string | undefined,
  hostName: string | undefined,
  reason: string | null,
  harness: string | null | undefined,
) => ReactNode;

/**
 * Upstream's *usual* message of New Chat, with the host's own sentence in its place. A missing
 * sign-in of Claude Code and GitHub Copilot reads as that of Codex.
 */
export function withHarnessSentence(usual: UsualMessage) {
  return (
    agentName: string | undefined,
    host: Host | null | undefined,
    reason: string | null,
    harness: string | null | undefined,
  ): ReactNode => {
    const login = reason === "needs-auth" && harness ? signInOf(harness) : null;
    const sentence = (
      <HarnessSentence harness={harness} host={host}>
        {login ? (
          <>
            {agentName} needs {login.name} authentication on {host?.name} — run{" "}
            <code>{login.command}</code> on that machine.
          </>
        ) : (
          usual(agentName, host?.name, reason, harness)
        )}
      </HarnessSentence>
    );
    if (reason !== "not-supported") return sentence;
    return (
      <>
        {NOT_SUPPORTED_TEXT}. {sentence}
      </>
    );
  };
}

function signInOf(harness: string) {
  if (isCopilotAccountHarness(harness)) return { name: "GitHub Copilot", command: "copilot login" };
  const claude = harness === "claude-sdk" || harnessAccountKey(harness) === "claude";
  return claude ? { name: "Claude", command: "claude auth login" } : null;
}

/** The agent whose sign-in dialog New Chat opens; every Copilot shares that of its terminal. */
export function setupAgent(
  agent: AvailableAgent | undefined,
): { harness: string; displayName: string } | null | undefined {
  const harness = agent?.harness;
  if (!harness || harness === "copilot-native" || !isCopilotAccountHarness(harness)) {
    return nativeCodingAgentForAvailableAgent(agent);
  }
  return { harness, displayName: forkTextName(harness) ?? agent.display_name };
}
