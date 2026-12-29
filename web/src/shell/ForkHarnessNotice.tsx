/** The host's own sentence on a harness it can't start, for New Chat and Settings. */
import type { ReactNode } from "react";

import { useHarnessReport } from "@/hooks/useHarnessReport";
import type { Host } from "@/hooks/useHosts";
import { useServerInfo } from "@/lib/CapabilitiesContext";
import { isFeatureEnabled } from "@/lib/capabilities";
import { refusalOf, reportRowFor } from "@/lib/harnessReport";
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
  /** What stands there without a sentence: an older host, or the feature is off. */
  children?: ReactNode;
}

/** Which version was found, which is needed and what to do: `omni setup` says the same. */
export function HarnessSentence({ harness, host, children = null }: HarnessSentenceProps) {
  const enabled = isFeatureEnabled(useServerInfo(), "harness_install");
  const report = useHarnessReport(host?.host_id ?? null, enabled, false);
  if (!harness || !host) return children;
  const row = reportRowFor(report.data?.harnesses ?? [], harness);
  const refusal = refusalOf(harness, harnessStatus(harness, host).reason, row);
  if (!refusal) return children;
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

/** Upstream's *usual* message of New Chat, with the host's own sentence in its place. */
export function withHarnessSentence(usual: UsualMessage) {
  return (
    agentName: string | undefined,
    host: Host | null | undefined,
    reason: string | null,
    harness: string | null | undefined,
  ): ReactNode => (
    <HarnessSentence harness={harness} host={host}>
      {usual(agentName, host?.name, reason, harness)}
    </HarnessSentence>
  );
}
