import { type ReactNode, useMemo } from "react";
import { useAcpHarnessIds, useHarnessLabels } from "@/lib/agentLabels";
import { Link } from "@/lib/routing";
import { cn } from "@/lib/utils";
import type { Host } from "@/hooks/useHosts";

import { harnessAccountKey } from "@/lib/nativeHarnessModes";
import { harnessRowEntries, type HarnessRowEntries } from "./search/catalog/forkHarnessPages";
import { SettingsItem } from "./search/SettingsItem";
import { settingsControlProps } from "./search/settingsControl";
import type { HarnessVersionView } from "@/lib/harnessReport";
import { HarnessVersionFooter } from "./HarnessVersionInfo";
import { buildAcpHarnessRows, type HarnessRow } from "@/lib/harnessRows";
import { FORK_ACP_ALWAYS_IDS, FORK_ACP_DISPLAY_NAMES, FORK_GRID_ROWS } from "@/lib/forkHarnessRows";
import {
  copilotSignInStatus,
  copilotCardLabel,
  isCopilotAccountHarness,
} from "@/lib/forkCopilotAccount";

export function accountLabel(host: Host | null, harness: string, kind: HarnessRow["kind"]) {
  const account = host?.harness_accounts?.[harnessAccountKey(harness)];
  if (!account) return undefined;
  if (account.kind === "providers") {
    if (kind !== "native" && isCopilotAccountHarness(harness)) {
      return copilotCardLabel(account.providers ?? []);
    }
    const labels = (account.providers ?? []).map((provider) => provider.label);
    return labels.length > 0 ? labels.join(", ") : undefined;
  }
  return [account.email, account.plan].filter(Boolean).join(" · ") || undefined;
}

export function useHarnessEntries(row: HarnessRow): HarnessRowEntries {
  const { harness, name, description } = row;
  return useMemo(
    () => harnessRowEntries({ harness, name, description }),
    [harness, name, description],
  );
}

export function hostSignInStatus(host: Host | null, harness: string) {
  return copilotSignInStatus(harness, host?.harness_accounts?.[harnessAccountKey(harness)]);
}

export function useHarnessRows(
  native: HarnessRow[],
  sortedHosts: Host[],
  curatedOut: ReadonlySet<string>,
) {
  const acpHarnessIds = useAcpHarnessIds();
  const harnessLabels = useHarnessLabels();
  return useMemo(
    () =>
      [
        ...native,
        ...FORK_GRID_ROWS,
        ...buildAcpHarnessRows({
          hosts: sortedHosts,
          builtinIds: acpHarnessIds,
          labels: harnessLabels,
          displayNames: FORK_ACP_DISPLAY_NAMES,
          alwaysIds: FORK_ACP_ALWAYS_IDS,
        }).map((row) => ({ ...row, description: "" })),
      ].filter((row) => !curatedOut.has(row.harness)),
    [native, sortedHosts, acpHarnessIds, harnessLabels, curatedOut],
  );
}

export function HarnessGrid({
  rows,
  active,
  children,
}: {
  rows: HarnessRow[];
  active: boolean;
  children: (row: HarnessRow) => ReactNode;
}) {
  const className = cn("grid grid-cols-1 gap-3 @[520px]:grid-cols-2", !active && "opacity-50");
  const acp = rows.filter((row) => row.kind === "acp");
  return (
    <>
      <div className={className}>{rows.filter((row) => row.kind !== "acp").map(children)}</div>
      {acp.length > 0 && (
        <section className="mt-6 flex flex-col gap-3" data-testid="harness-acp-rows">
          <h2 className="text-xs font-medium tracking-wide text-muted-foreground uppercase">
            ACP agents
          </h2>
          <p className="text-sm text-muted-foreground">
            Coding agents you can run through Omnigent with their own command-line tools.
          </p>
          <div className={className}>{acp.map(children)}</div>
        </section>
      )}
    </>
  );
}

export function HarnessCardFrame({
  entry,
  card,
  version,
  unreported,
  opensDetail,
  ready,
  statusId,
  descriptionId,
  children: body,
}: {
  entry: HarnessRow;
  card: HarnessRowEntries["card"];
  version: HarnessVersionView | null;
  unreported: boolean;
  opensDetail: boolean;
  ready: boolean;
  statusId: string;
  descriptionId: string;
  children: ReactNode;
}) {
  // A row the host doesn't report has no installed version to show.
  const footer = version && !unreported ? <HarnessVersionFooter version={version} /> : null;
  const className =
    "flex flex-col gap-2 rounded-xl border border-border bg-card p-4 transition-colors";
  // The grid cell wraps the card so search can reveal it; the card still fills the cell's height.
  return (
    <SettingsItem entry={card} className={cn("grid", entry.kind === "acp" && "[&_p:empty]:hidden")}>
      {opensDetail ? (
        // The footer's buttons sit beside the link, not inside it.
        <div
          className={cn(
            "flex flex-col rounded-xl border border-border bg-card transition-colors",
            // Only cards that open a details page get the hover, so it reads as clickable.
            "hover:border-foreground/20 hover:bg-muted/50 has-[a:focus-visible]:ring-3 has-[a:focus-visible]:ring-ring/50",
          )}
        >
          <Link
            {...settingsControlProps(card, "open")}
            aria-describedby={`${statusId} ${descriptionId}`}
            to={`/settings/harnesses/${entry.harness}${ready ? "" : "?tab=settings"}`}
            className={cn(
              "flex flex-1 flex-col gap-2 rounded-xl p-4 focus-visible:outline-none",
              footer && "pb-2",
            )}
            data-testid={`harness-card-${entry.harness}`}
            componentId="settings.harnesses.open"
          >
            {body}
          </Link>
          {footer && <div className="px-4 pb-4">{footer}</div>}
        </div>
      ) : (
        <div className={className} data-testid={`harness-card-${entry.harness}`}>
          {body}
          {footer}
        </div>
      )}
    </SettingsItem>
  );
}
