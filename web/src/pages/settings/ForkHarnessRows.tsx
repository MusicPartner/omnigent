import { createContext, type ReactNode, useContext, useMemo } from "react";
import { useAcpHarnessIds, useHarnessLabels } from "@/lib/agentLabels";
import { Link } from "@/lib/routing";
import { TriangleAlertIcon } from "lucide-react";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { hostDiskWarning } from "@/lib/hostDiskStatus";
import { cn } from "@/lib/utils";
import type { Host } from "@/hooks/useHosts";

import { harnessAccountKey } from "@/lib/nativeHarnessModes";
import type { harnessStatus } from "@/lib/harnessFix";
import { FORK_HARNESS_DESCRIPTIONS, hiddenSearchWords } from "./search/catalog/forkHarnessMembers";
import { harnessRowEntries } from "./search/catalog/forkHarnessPages";
import { AcpAgentsSection } from "./ForkAcpAgentForm";
import { ForkHarnessReadyStatus } from "./ForkHarnessReadyStatus";
import { SettingsItem } from "./search/SettingsItem";
import { settingsControlProps } from "./search/settingsControl";
import type { HarnessVersions } from "@/hooks/useHarnessReport";
import type { HarnessVersionView } from "@/lib/harnessReport";
import { HarnessVersionFooter } from "./HarnessVersionInfo";
import { buildAcpHarnessRows, rowUnreported, type HarnessRow } from "@/lib/harnessRows";
import { FORK_HARNESS_NAMES } from "@/lib/forkHarnessNames";
import {
  FORK_ACP_ALWAYS_IDS,
  FORK_GRID_ROWS,
  forkAcpDisplayNames,
  isCustomAcpAgent,
} from "@/lib/forkHarnessRows";
import {
  copilotProviders,
  copilotSignInStatus,
  isCopilotAccountHarness,
  type SignInStatus,
} from "@/lib/forkCopilotAccount";
import { HarnessSentence, sentenceText, useHarnessRefusal } from "@/shell/ForkHarnessNotice";

// The Harnesses page takes it from here with the rest of its rows.
export { HarnessSentence };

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

/** What a fork row says instead of the native status text; null keeps the native text. */
export function forkStatusText(
  { entry, host, signIn }: StatusRow,
  status: ReturnType<typeof harnessStatus>,
  enhanced: boolean,
  credential?: string,
) {
  if (rowUnreported(entry, host)) {
    return <span className="text-xs text-muted-foreground">Not reported by this host</span>;
  }
  if (status.reason === "not-supported") {
    return (
      <span className="flex w-fit items-center gap-1 text-xs text-amber-600 dark:text-amber-500">
        <TriangleAlertIcon className="size-3.5" aria-hidden />
        Not supported on Windows
      </span>
    );
  }
  // The terminal Copilot is a native row with the same account line as the other two.
  const copilot = isCopilotAccountHarness(entry.harness);
  if (status.ready && (entry.kind !== "native" || copilot)) {
    const account = host?.harness_accounts?.[harnessAccountKey(entry.harness)];
    const ownSignIn = enhanced ? copilotSignInStatus(entry.harness, account) : null;
    const gateway = host?.gateway_inference?.[entry.harness] === true;
    return (
      <ForkHarnessReadyStatus
        signIn={signIn === undefined ? ownSignIn : signIn}
        credential={isCustomAcpAgent(entry.harness) ? undefined : credential}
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
  host,
  versions,
  children,
}: {
  rows: HarnessRow[];
  host: Host | null;
  versions: HarnessVersions;
  children: (row: HarnessRow) => ReactNode;
}) {
  const className = cn("grid grid-cols-1 gap-3 @[520px]:grid-cols-2", !host && "opacity-50");
  const acp = rows.filter((row) => row.kind === "acp");
  return (
    <VersionsContext.Provider value={versions}>
      <div className={className}>{rows.filter((row) => row.kind !== "acp").map(children)}</div>
      <AcpAgentsSection host={host} cards={acp.map(children)} className={className} />
    </VersionsContext.Provider>
  );
}

/** A notice of its own for a machine that is low on disk space, with each full volume. */
export function DiskNotice({ host }: { host: Host }) {
  const title = hostDiskWarning(host);
  if (!title) return null;
  return (
    <Alert
      role="status"
      className={cn(
        "my-6",
        host.disk_status?.level === "critical"
          ? "border-destructive/50 bg-destructive/5 text-destructive"
          : "border-amber-500/30 bg-amber-500/10 *:[svg]:text-amber-600 dark:*:[svg]:text-amber-500",
      )}
    >
      <TriangleAlertIcon aria-hidden />
      <AlertTitle>{title}</AlertTitle>
      <AlertDescription className="text-foreground/80">
        {host.disk_status?.volumes
          .filter((v) => v.level !== "normal")
          .map((v) => (
            <div key={v.path}>
              {(v.free_bytes / 1024 ** 3).toFixed(1)} GiB free of{" "}
              {(v.total_bytes / 1024 ** 3).toFixed(0)} GiB on {v.path}
            </div>
          ))}
        <p>Free space to keep git writes and sessions working.</p>
      </AlertDescription>
    </Alert>
  );
}

/** Why the host can't start a card's harness. */
export function CardSentence({ entry, host }: Pick<StatusRow, "entry" | "host">) {
  const refusal = useHarnessRefusal(entry.harness, host);
  if (!host || !refusal) return null;
  return (
    <p className="text-xs text-muted-foreground">
      {"Can’t start: "}
      {sentenceText(refusal)}
    </p>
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
  // A row the host doesn't report has no installed version to show, and a person's own agent
  // whose version the host could not read has nothing to say about it.
  const unread = isCustomAcpAgent(entry.harness) && version?.row.installed_version === null;
  // An older host can report the version of Copilot ACP for its too old Copilot terminal.
  const another = status.reason === "version-too-low" && version?.row.status === "ok";
  // An update would not make a harness start that its system can't run.
  const refused = status.reason === "not-supported";
  const footer =
    version && !unread && !another && !refused && !rowUnreported(entry, host) ? (
      <HarnessVersionFooter version={version} entry={versionEntry} />
    ) : null;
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
            {children}
          </Link>
          {footer && <div className="px-4 pb-4">{footer}</div>}
        </div>
      ) : (
        <div className={className} data-testid={`harness-card-${entry.harness}`}>
          {children}
          {footer}
        </div>
      )}
    </SettingsItem>
  );
}
