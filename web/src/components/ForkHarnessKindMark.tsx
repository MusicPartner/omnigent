/**
 * Fork feature: a mark on a harness icon for the kind of integration. A terminal entry has none,
 * one without a terminal shows "SDK" and an ACP agent shows "ACP".
 */
import { QueryClientContext } from "@tanstack/react-query";
import { type ComponentType, type SVGProps, useContext } from "react";

import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from "@/components/ui/tooltip";
import type { AvailableAgent } from "@/hooks/useAvailableAgents";
import {
  BRAIN_HARNESS_LABELS,
  capitalizeAgentName,
  useAcpHarnessIds,
  useHarnessLabels,
} from "@/lib/agentLabels";
import { harnessKind } from "@/lib/harnessRows";

type Icon = ComponentType<SVGProps<SVGSVGElement>>;
type Agent = Pick<AvailableAgent, "name" | "harness">;

const MARKS = { sdk: "SDK", acp: "ACP" } as const;
// An icon below 16px has no room for text, so it gets a dot with a tooltip.
const SMALL_ICON = /(^|\s)size-[0-3](\.5)?(\s|$)/;

interface MarkedIconProps extends SVGProps<SVGSVGElement> {
  glyph: Icon;
  agentName: string;
  harness: string;
}

interface Catalog {
  labels?: Readonly<Record<string, string>>;
  acpHarnesses?: ReadonlySet<string>;
}

function KindIcon({
  glyph: Glyph,
  agentName,
  harness,
  labels = BRAIN_HARNESS_LABELS,
  acpHarnesses,
  ...props
}: MarkedIconProps & Catalog) {
  const kind = harnessKind(harness, { labels, acpHarnesses });
  if (kind !== "sdk" && kind !== "acp") return <Glyph {...props} />;
  const mark = MARKS[kind];
  const small = SMALL_ICON.test(props.className ?? "");
  // A picker reads the agent's name after the icon (an ACP agent's is its catalog label), so
  // a name that already says the kind is not read twice.
  const spoken = (kind === "acp" && labels[harness]) || capitalizeAgentName(agentName);
  const named = new RegExp(`\\b${mark}\\b`).test(spoken);
  // The mark holds no text node: a list such as a select searches its options' text. A screen
  // reader gets the kind from the label.
  const icon = (
    <span className="relative inline-flex shrink-0" data-harness-kind={kind}>
      <Glyph {...props} />
      <span
        data-testid="harness-kind-mark"
        data-mark={mark}
        // Written out: the Settings source guard reads a computed role as a control.
        role="img"
        aria-label={mark}
        aria-hidden={named || undefined}
        className={
          small
            ? // Above a row's link overlay and inside an unclickable badge, so it can be hovered.
              "pointer-events-auto absolute -right-0.5 -bottom-0.5 z-[1] size-1.5 rounded-full bg-foreground ring-1 ring-background"
            : "pointer-events-none absolute -right-1.5 -bottom-1 rounded-sm bg-background px-px text-[7px]/[8px] font-semibold text-foreground ring-1 ring-border before:content-[attr(data-mark)]"
        }
      />
    </span>
  );
  if (!small) return icon;
  return (
    <TooltipProvider>
      <Tooltip>
        <TooltipTrigger asChild>{icon}</TooltipTrigger>
        <TooltipContent>{mark}</TooltipContent>
      </Tooltip>
    </TooltipProvider>
  );
}

/** Adds what `/v1/harnesses` declares: the app's cached answer, fetched only for an unknown id. */
function CatalogKindIcon(props: MarkedIconProps) {
  const unknown = harnessKind(props.harness) === undefined;
  const labels = useHarnessLabels(unknown);
  const acpHarnesses = useAcpHarnessIds(unknown);
  return <KindIcon {...props} labels={labels} acpHarnesses={acpHarnesses} />;
}

function MarkedIcon(props: MarkedIconProps) {
  // An icon rendered without a query client has the built-in knowledge only.
  return useContext(QueryClientContext) ? <CatalogKindIcon {...props} /> : <KindIcon {...props} />;
}

/** Wraps the icon lookup so every harness icon it answers carries its kind. */
export function withKindMark(glyphFor: (agent: Agent) => Icon): (agent: Agent) => Icon {
  // One component per glyph, agent and harness, so a render never remounts the icon.
  const marked = new Map<Icon, Map<string, Icon>>();
  return (agent) => {
    const glyph = glyphFor(agent);
    const { name, harness } = agent;
    // nessie is a bundle agent with its own logo, like polly and debby.
    if (!harness || name === "nessie" || harnessKind(harness) === "native") return glyph;
    const byAgent = marked.get(glyph) ?? new Map<string, Icon>();
    marked.set(glyph, byAgent);
    const key = JSON.stringify([name, harness]);
    let icon = byAgent.get(key);
    if (!icon) {
      icon = (props) => <MarkedIcon {...props} glyph={glyph} agentName={name} harness={harness} />;
      byAgent.set(key, icon);
    }
    return icon;
  };
}
