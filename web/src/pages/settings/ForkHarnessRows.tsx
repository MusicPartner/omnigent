import { createContext, type ReactNode, useContext, useMemo } from "react";
import { TriangleAlertIcon } from "lucide-react";
import { useAcpHarnessIds, useHarnessLabels } from "@/lib/agentLabels";
import { Link } from "@/lib/routing";
import { cn } from "@/lib/utils";
import type { Host } from "@/hooks/useHosts";

import { harnessAccountKey } from "@/lib/nativeHarnessModes";
import type { harnessStatus } from "@/lib/harnessFix";
import { FORK_HARNESS_DESCRIPTIONS, hiddenSearchWords } from "./search/catalog/forkHarnessMembers";
import { harnessRowEntries } from "./search/catalog/forkHarnessPages";
import { ForkHarnessReadyStatus } from "./ForkHarnessReadyStatus";
import { SettingsItem } from "./search/SettingsItem";
import { settingsControlProps } from "./search/settingsControl";
import { type HarnessVersions, useCopilotTerminalRow } from "@/hooks/useHarnessReport";
import { useServerInfo } from "@/lib/CapabilitiesContext";
import { isFeatureEnabled } from "@/lib/capabilities";
import type { HarnessVersionView } from "@/lib/harnessReport";
import { HarnessVersionFooter } from "./HarnessVersionInfo";
import { buildAcpHarnessRows, rowUnreported, type HarnessRow } from "@/lib/harnessRows";
import { FORK_HARNESS_NAMES } from "@/lib/forkHarnessNames";
import {
  FORK_ACP_ALWAYS_IDS,
  FORK_GRID_ROWS,
  forkAcpDisplayNames,
  terminalOutdated,
} from "@/lib/forkHarnessRows";
import {
  copilotProviders,
  copilotSignInStatus,
  isCopilotAccountHarness,
  type SignInStatus,
} from "@/lib/forkCopilotAccount";
import { byHandLine } from "@/lib/forkCopilotByHand";

const CLI = "acp:copilot-cli";

/** A row on the selected host, as the status text reads it. */
export interface StatusRow {
  entry: HarnessRow;
  host: Host | null;
  /** The details page's sign-in status; a card derives its own. */
  signIn?: SignInStatus | null;
}

/** A row's name beside its icon, whose mark already shows the kind a screen reader is told. */
export function name(row: HarnessRow): ReactNode {
  if (row.harness !== "copilot") return row.name;
  const shown = FORK_HARNESS_NAMES.copilot;
  return (
    <>
      {shown} <span className="sr-only">{row.name.slice(shown.length + 1)}</span>
    </>
  );
}

/** Whether the harness filter's `query`, in lower case, finds `entry`. */
export function matchesFilter(
  entry: Pick<HarnessRow, "harness" | "name" | "description">,
  query: string,
): boolean {
  return [entry.name, entry.description, ...hiddenSearchWords(entry.harness)].some((text) =>
    text.toLowerCase().includes(query),
  );
}

/** An amber status with the warning sign upstream's cards give theirs. */
function warning(text: string) {
  return (
    <span className="flex w-fit items-center gap-1 text-xs text-amber-600 dark:text-amber-500">
      <TriangleAlertIcon className="size-3.5" aria-hidden />
      {text}
    </span>
  );
}

/** The host's report on a terminal it lists as too old, as it also does an unread version. */
function useOutdatedTerminal(host: Host) {
  const enabled = isFeatureEnabled(useServerInfo(), "harness_install");
  return useCopilotTerminalRow(host.host_id, enabled);
}

function TerminalStatus({ host }: { host: Host }) {
  const { row } = useOutdatedTerminal(host);
  return warning(row?.installed_version === null ? "Version unknown" : "Update needed");
}

interface TerminalDescriptionProps {
  host: Host;
  usual: string;
  /** Whether the card opens the page that shows the command. */
  opens: boolean;
}

function TerminalDescription({ host, usual, opens }: TerminalDescriptionProps) {
  const { row, loading } = useOutdatedTerminal(host);
  if (loading) return usual;
  const open = "Open for the update command.";
  // The status line says that a version is unread; without a report nothing says which it is.
  if (!row || row.installed_version === null) return opens ? open : usual;
  return opens ? `Too old to start sessions. ${open}` : "Too old to start sessions.";
}

/** A card's description line; a terminal the host can't use says what is wrong in its place. */
export function cardDescription(entry: HarnessRow, host: Host | null, opens: boolean): ReactNode {
  if (!host || !terminalOutdated(entry.harness, host)) return entry.description;
  return <TerminalDescription host={host} usual={entry.description} opens={opens} />;
}

/** The host's own advice: it has both versions and knows of a program named by variable. */
function TerminalAdvice({ host }: { host: Host }) {
  const { row, loading } = useOutdatedTerminal(host);
  if (row?.cannot_start) return `On ${host.name}: ${row.cannot_start}`;
  return (
    <>
      GitHub Copilot on {host.name} needs an update.
      {!loading && (
        <>
          {" "}
          Run <code>copilot --no-auto-update update</code> there, or change OMNIGENT_COPILOT_PATH if
          it is set.
        </>
      )}
    </>
  );
}

/** What to do about a terminal the host can't use, or null: the line that stands for Update. */
export function terminalUpdate(harness: string, host: Host | null): ReactNode {
  if (!host || !terminalOutdated(harness, host)) return null;
  return <TerminalAdvice host={host} />;
}

/** What a fork row says instead of the native status text; null keeps the native text. */
export function forkStatusText(
  { entry, host, signIn }: StatusRow,
  status: ReturnType<typeof harnessStatus>,
  enhanced: boolean,
  credential?: string,
) {
  const byHand = byHandLine(entry.harness, host);
  if (byHand) {
    return <span className="text-xs text-amber-600 dark:text-amber-500">{byHand}</span>;
  }
  if (rowUnreported(entry, host)) {
    return <span className="text-xs text-muted-foreground">Not reported by this host</span>;
  }
  // The terminal Copilot is a native row with the same account line as the other two.
  const copilot = isCopilotAccountHarness(entry.harness);
  if (status.reason === "needs-auth" && (copilot || entry.kind === "acp")) {
    return warning("Not signed in");
  }
  if (host && terminalOutdated(entry.harness, host)) return <TerminalStatus host={host} />;
  if (status.ready && (entry.kind !== "native" || copilot)) {
    const account = host?.harness_accounts?.[harnessAccountKey(entry.harness)];
    const ownSignIn = enhanced ? copilotSignInStatus(entry.harness, account) : null;
    const gateway = host?.gateway_inference?.[entry.harness] === true;
    return (
      <ForkHarnessReadyStatus
        signIn={signIn === undefined ? ownSignIn : signIn}
        credential={credential}
        providers={copilot && !gateway ? copilotProviders(account, entry.harness) : null}
        // The details page lists the accounts below, so its line has no list of its own.
        accountsEntry={signIn === undefined ? harnessRowEntries(entry).accounts : undefined}
      />
    );
  }
  return null;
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
          displayNames: forkAcpDisplayNames(harnessLabels),
          alwaysIds: FORK_ACP_ALWAYS_IDS,
        }).map((row) => ({
          ...row,
          // An entry with other arguments, `...--name`, may ask permission for less.
          description:
            row.harness === CLI
              ? FORK_HARNESS_DESCRIPTIONS[CLI]
              : "A coding agent over ACP. Policies check only what it asks you to approve.",
        })),
      ].filter((row) => !curatedOut.has(row.harness)),
    [native, sortedHosts, acpHarnessIds, harnessLabels, curatedOut],
  );
}

const VersionsContext = createContext<HarnessVersions | null>(null);

/** The version line for a card in the grid; null when the host does not report the harness. */
export function useCardVersion(row: HarnessRow): HarnessVersionView | null {
  return useContext(VersionsContext)?.forHarness(row.harness) ?? null;
}

export function HarnessGrid({
  rows,
  active,
  versions,
  children,
}: {
  rows: HarnessRow[];
  active: boolean;
  versions: HarnessVersions;
  children: (row: HarnessRow) => ReactNode;
}) {
  const className = cn("grid grid-cols-1 gap-3 @[520px]:grid-cols-2", !active && "opacity-50");
  const acp = rows.filter((row) => row.kind === "acp");
  return (
    <VersionsContext.Provider value={versions}>
      <div className={className}>{rows.filter((row) => row.kind !== "acp").map(children)}</div>
      {acp.length > 0 && (
        <section className="mt-6 flex flex-col gap-3" data-testid="harness-acp-rows">
          <h2 className="text-xs font-medium tracking-wide text-muted-foreground uppercase">
            ACP agents
          </h2>
          <p className="text-sm text-muted-foreground">
            Other coding agents you can run on your hosts. To add one, run <code>omni setup</code>{" "}
            on the host that should run it.
          </p>
          <div className={className}>{acp.map(children)}</div>
        </section>
      )}
    </VersionsContext.Provider>
  );
}

/**
 * The card of a row with a version footer, whose buttons can't sit inside the card's link, and
 * of an ACP row.
 */
export function HarnessCardFrame({
  entry,
  host,
  version,
  opensDetail,
  status,
  statusId,
  descriptionId,
  children,
}: {
  entry: HarnessRow;
  host: Host | null;
  version: HarnessVersionView | null;
  opensDetail: boolean;
  status: ReturnType<typeof harnessStatus>;
  statusId: string;
  descriptionId: string;
  children: ReactNode;
}) {
  const { card, version: versionEntry } = harnessRowEntries(entry);
  // A row the host doesn't report has no installed version to show.
  const footer =
    version && !rowUnreported(entry, host) ? (
      <HarnessVersionFooter
        version={version}
        entry={versionEntry}
        // "Supported" would be untrue beside "Update needed".
        statusless={terminalOutdated(entry.harness, host)}
      />
    ) : null;
  // Both Copilot rows get one report, whose reason may be the terminal's: it is an ACP
  // agent's own only when the agent itself can't start.
  const stopped = status.reason === "unconfigured" || status.reason === "binary-missing";
  const refusal = entry.kind === "acp" && stopped ? version?.row.cannot_start : undefined;
  const body = (
    <>
      {children}
      {refusal && <p className="text-xs text-muted-foreground">Can’t start: {refusal}</p>}
    </>
  );
  const className =
    "flex flex-col gap-2 rounded-xl border border-border bg-card p-4 transition-colors";
  // The grid cell wraps the card so search can reveal it; the card still fills the cell's height.
  return (
    <SettingsItem entry={card} className="grid">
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
            to={`/settings/harnesses/${entry.harness}${status.ready ? "" : "?tab=settings"}`}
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
