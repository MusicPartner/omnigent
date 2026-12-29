/** The host's own sentence on a harness it can't start, for New Chat and Settings. */
import type { ReactNode } from "react";

import { useHarnessReport } from "@/hooks/useHarnessReport";
import type { Host } from "@/hooks/useHosts";
import { isCopilotAccountHarness } from "@/lib/forkCopilotAccount";
import { isExplained, refusalOf, reportRowFor } from "@/lib/harnessReport";
import { harnessStatus } from "@/lib/harnessFix";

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
 * sign-in of GitHub Copilot reads as that of Codex.
 */
export function withHarnessSentence(usual: UsualMessage) {
  return (
    agentName: string | undefined,
    host: Host | null | undefined,
    reason: string | null,
    harness: string | null | undefined,
  ): ReactNode => (
    <HarnessSentence harness={harness} host={host}>
      {reason === "needs-auth" && harness && isCopilotAccountHarness(harness) ? (
        <>
          {agentName} needs GitHub Copilot authentication on {host?.name} — run{" "}
          <code>copilot login</code> on that machine.
        </>
      ) : (
        usual(agentName, host?.name, reason, harness)
      )}
    </HarnessSentence>
  );
}
