/**
 * Fork feature (upstream candidate): read-only Settings → Harnesses cards for the Copilot SDK
 * harness and the ACP agents hosts report. Setup runs on the host (the hint says how), so the
 * cards carry no button that would open the native install/sign-in dialog.
 */
import { useMemo } from "react";
import { CheckCircle2Icon, TriangleAlertIcon } from "lucide-react";

import type { Host } from "@/hooks/useHosts";
import {
  buildForkHarnessRows,
  forkHarnessStatus,
  type ForkHarnessRow,
} from "@/lib/forkHarnessRows";
import { ComposerAgentIcon } from "@/shell/NewChatDialog";

function StatusLine({ status }: { status: ReturnType<typeof forkHarnessStatus> }) {
  if (status.ready) {
    return (
      <span className="flex items-center gap-1 text-xs text-green-600 dark:text-green-400">
        <CheckCircle2Icon className="size-3.5" aria-hidden />
        Configured
      </span>
    );
  }
  if (status.unknown) {
    return <span className="text-xs text-muted-foreground">Not reported by this host</span>;
  }
  return (
    <span className="flex items-center gap-1 text-xs text-amber-600 dark:text-amber-500">
      <TriangleAlertIcon className="size-3.5" aria-hidden />
      Needs setup
    </span>
  );
}

function ForkHarnessCard({ row, host }: { row: ForkHarnessRow; host: Host | null }) {
  const status = forkHarnessStatus(row, host);
  return (
    <div
      className="flex flex-col gap-2 rounded-xl border border-border bg-card p-4"
      data-testid={`harness-card-${row.harness}`}
    >
      <div className="flex min-w-0 items-center gap-3">
        <div className="flex size-10 shrink-0 items-center justify-center rounded-lg border border-border [&_img]:size-5 [&_svg]:size-5">
          <ComposerAgentIcon agent={{ name: row.harness, harness: row.harness }} />
        </div>
        <div className="flex min-w-0 flex-col">
          <span className="truncate text-ui font-medium text-foreground">{row.name}</span>
          <StatusLine status={status} />
        </div>
      </div>
      <p className="line-clamp-2 text-sm text-muted-foreground">{row.description}</p>
      {status.hint && (
        <p className="text-xs text-muted-foreground" data-testid={`harness-hint-${row.harness}`}>
          {status.hint}
        </p>
      )}
    </div>
  );
}

/**
 * Copilot and ACP cards under the native grid.
 *
 * @param hosts - Every host the page lists; ACP agents any online host reports get a card.
 * @param host - The selected host the cards' status is read from.
 * @param query - The page's search text, matched against name and description.
 * @param configuredOnly - Show only rows that are ready on the selected host.
 * @param curatedOut - Harness ids the deployment hides.
 */
export function SettingsForkHarnessRows({
  hosts,
  host,
  query,
  configuredOnly,
  curatedOut,
}: {
  hosts: readonly Host[];
  host: Host | null;
  query: string;
  configuredOnly: boolean;
  curatedOut: ReadonlySet<string>;
}) {
  const rows = useMemo(() => {
    const q = query.trim().toLowerCase();
    return buildForkHarnessRows(hosts).filter(
      (row) =>
        !curatedOut.has(row.harness) &&
        (!configuredOnly || forkHarnessStatus(row, host).ready) &&
        (!q || row.name.toLowerCase().includes(q) || row.description.toLowerCase().includes(q)),
    );
  }, [hosts, host, query, configuredOnly, curatedOut]);
  if (rows.length === 0) return null;
  return (
    <section className="mt-6 flex flex-col gap-3" data-testid="harness-fork-rows">
      <h2 className="text-xs font-medium tracking-wide text-muted-foreground uppercase">
        Copilot and ACP agents
      </h2>
      <div className="grid grid-cols-1 gap-3 @[520px]:grid-cols-2">
        {rows.map((row) => (
          <ForkHarnessCard key={row.harness} row={row} host={host} />
        ))}
      </div>
    </section>
  );
}
