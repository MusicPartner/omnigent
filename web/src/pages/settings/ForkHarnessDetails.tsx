import { KeyRoundIcon, TriangleAlertIcon } from "lucide-react";
import { cn } from "@/lib/utils";
import type { SettingsControlProps } from "./search/settingsControl";
import type { SignInStatus } from "@/lib/forkCopilotAccount";
import { missingHarnessCredentialCopy } from "@/lib/harnessSetup";
import type { ReactNode } from "react";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { useSearchParams } from "@/lib/routing";
import { useHarnessStartup, type HarnessStartup, type Host } from "@/hooks/useHosts";
import type { InventoryHarness } from "@/hooks/useHarnessInventory";
import { ApiError } from "@/lib/sessionsApi";
import { INVENTORY_COUNT_SEPARATOR, INVENTORY_KIND_LABELS } from "./search/catalog/harnesses";
import { useHarnessSetupSteps } from "@/lib/agentLabels";
import { forkCredentialCopy } from "@/lib/forkCopilotAccount";
import { harnessAccountKey } from "@/lib/nativeHarnessModes";
import type { HarnessRow } from "@/lib/harnessRows";
import { ModelConnectionsSection, useCopilotModelConnections } from "./ForkHarnessModelConnections";
import { harnessFixMode, type harnessStatus } from "@/lib/harnessFix";

// Where a family's rows come from, shown above each of its lists.
export const SOURCE_NOTES: Partial<Record<InventoryHarness, string>> = {
  copilot: "From your Copilot configuration",
};

/** A labelled group of MCP servers, such as those Omnigent passes a harness. */
export function McpGroup({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="mb-6 flex flex-col gap-2">
      <h3 className="text-ui font-medium">{title}</h3>
      {children}
    </section>
  );
}

export function AcpDetailTabs({
  host,
  harness,
  defaultTab,
  mcpCount,
  settings,
}: {
  host: Host;
  harness: string;
  defaultTab: "mcps" | "settings";
  mcpCount?: number;
  settings: ReactNode;
}) {
  // `?tab=settings` (the grid card's gear) opens on Settings, as it does on an inventory page.
  const [searchParams] = useSearchParams();
  return (
    <Tabs
      defaultValue={searchParams.get("tab") === "settings" ? "settings" : defaultTab}
      className="mt-8 gap-4"
    >
      <TabsList variant="line" className="w-full justify-start border-b border-border px-0">
        <TabsTrigger value="mcps" className="flex-none">
          {INVENTORY_KIND_LABELS.mcps}
          {mcpCount === undefined ? null : `${INVENTORY_COUNT_SEPARATOR}${mcpCount}`}
        </TabsTrigger>
        <TabsTrigger value="settings" className="flex-none">
          Settings
        </TabsTrigger>
      </TabsList>
      <TabsContent value="mcps">
        <McpGroup title="Passed by Omnigent">
          <AcpMcpServers host={host} harness={harness} />
        </McpGroup>
      </TabsContent>
      <TabsContent value="settings">{settings}</TabsContent>
    </Tabs>
  );
}

/** The MCP servers Omnigent passes this agent in `session/new`, from the host's launch settings. */
export function AcpMcpServers({ host, harness }: { host: Host; harness: string }) {
  const { data, error, isPending } = useHarnessStartup(host.host_id, harness);
  if (error instanceof ApiError && error.status === 404) {
    return (
      <p className="text-ui text-muted-foreground">
        Update Omnigent on {host.name} to see its MCP servers.
      </p>
    );
  }
  if (isPending) return <p className="text-ui text-muted-foreground">Loading MCP servers…</p>;
  if (error || !data) {
    return (
      <p className="text-ui text-muted-foreground">Couldn't load MCP servers from {host.name}.</p>
    );
  }
  const servers = data.session_mcp_servers;
  if (servers == null) {
    return (
      <p className="text-ui text-muted-foreground">
        Update Omnigent on {host.name} to see its MCP servers.
      </p>
    );
  }
  if (servers.length === 0) {
    return (
      <p className="text-ui text-muted-foreground">Omnigent passes no MCP servers to this agent.</p>
    );
  }
  return (
    <ul className="flex flex-col gap-2">
      {servers.map((name) => (
        <li key={name} className="rounded-xl border border-border p-3 text-ui">
          <code>{name}</code>
        </li>
      ))}
    </ul>
  );
}

export function useDetails(
  entry: HarnessRow,
  host: Host | null,
  status: ReturnType<typeof harnessStatus>,
  canFix: boolean,
  canSetup: boolean,
  credentialProblem: boolean,
) {
  const acp = entry.kind === "acp";
  const connections = useCopilotModelConnections(entry.harness, host);
  const attentionCount = connections.rows.filter((row) => row.mode.warning).length;
  const { data: startup } = useHarnessStartup(
    host?.host_id ?? "",
    entry.harness,
    !!host && acp && (status.ready || canFix),
  );
  const missingExecutable = acp && startup != null && !startup.resolved_path;
  const account = host?.harness_accounts?.[harnessAccountKey(entry.harness)];
  const loginCommand =
    useHarnessSetupSteps()[entry.harness]?.find((step) => step.kind === "auth")?.command ?? null;
  const forkCopy = host
    ? forkCredentialCopy({
        harness: entry.harness,
        name: entry.name,
        kind: entry.kind,
        installed: harnessFixMode(status.reason) !== "install",
        account,
        machine: host.name,
        loginCommand,
        needsAuth: credentialProblem,
        keyConnection: connections.keyConnection,
      })
    : null;
  const attention =
    attentionCount > 0 ? (
      <span className="text-xs text-amber-600 dark:text-amber-500">
        {attentionCount} {attentionCount === 1 ? "connection needs" : "connections need"} attention
      </span>
    ) : null;
  const signIn: SignInStatus | null = missingExecutable
    ? { text: "Executable not found", tone: "warning" }
    : canSetup
      ? (forkCopy?.status ?? null)
      : null;
  return { acp, connections, attention, signIn, startup, missingExecutable, forkCopy, account };
}

export function CredentialPanel({
  entry,
  host,
  status,
  canSetup,
  credentialProblem,
  credential,
  details,
  statusLabel,
  action,
}: {
  entry: HarnessRow;
  host: Host | null;
  status: ReturnType<typeof harnessStatus>;
  canSetup: boolean;
  credentialProblem: boolean;
  credential: { label: string; description: string };
  details: ReturnType<typeof useDetails>;
  statusLabel: string;
  action?: { label: string; onClick: () => void; control: SettingsControlProps };
}) {
  const { acp, connections, account, forkCopy, missingExecutable } = details;
  return (
    <>
      <CredentialCard
        label={
          account?.expired && credentialProblem
            ? "Sign-in expired"
            : credentialProblem
              ? "Not signed in"
              : credential.label
        }
        description={
          account?.expired && credentialProblem ? (
            credential.description
          ) : credentialProblem && host && !forkCopy ? (
            missingHarnessCredentialCopy(entry.harness, entry.name, host.name)
          ) : forkCopy?.command && host ? (
            <>
              {credential.description} <code>{forkCopy.command}</code> on {host.name}.
            </>
          ) : (
            credential.description
          )
        }
        details={forkCopy?.details}
        ready={status.ready && !missingExecutable}
        signIn={status.ready ? forkCopy?.status : undefined}
        warning={credentialProblem || (status.ready && forkCopy?.status?.tone === "warning")}
        showStatus={canSetup && !missingExecutable && !(acp && credentialProblem)}
        statusLabel={statusLabel}
        action={action}
      />{" "}
      {host && (
        <ModelConnectionsSection harness={entry.harness} acp={acp} connections={connections} />
      )}
    </>
  );
}
/** Where the harness's login comes from. */
function CredentialCard({
  label,
  description,
  details,
  ready,
  signIn,
  warning,
  showStatus,
  statusLabel,
  action,
}: {
  label: string;
  description: ReactNode;
  /** Further plain lines under the description, such as a Copilot model list. */
  details?: string[];
  ready: boolean;
  /** Shown in place of "Configured" when the machine has no sign-in to report. */
  signIn?: SignInStatus;
  warning: boolean;
  showStatus: boolean;
  statusLabel: string;
  action?: { label: string; onClick: () => void; control: SettingsControlProps };
}) {
  const body = (
    <>
      <span
        className={cn(
          "flex size-8 shrink-0 items-center justify-center rounded-lg",
          warning ? "bg-amber-500/15" : "bg-muted",
        )}
      >
        <KeyRoundIcon
          className={cn(
            "size-4",
            warning ? "text-amber-600 dark:text-amber-500" : "text-muted-foreground",
          )}
        />
      </span>
      <span className="flex min-w-0 flex-1 flex-col text-left">
        <span
          className={cn("text-ui font-medium", warning && "text-amber-700 dark:text-amber-300")}
        >
          {warning && <TriangleAlertIcon className="mr-1 inline size-3.5" aria-hidden />}
          {label}
        </span>
        <span className="text-xs text-muted-foreground">{description}</span>
        {details?.map((line) => (
          <span key={line} className="text-xs text-muted-foreground">
            {line}
          </span>
        ))}
      </span>
      {action ? (
        <span className="inline-flex h-7 shrink-0 items-center justify-center rounded-[var(--radius-md)] bg-primary px-2.5 text-ui text-primary-foreground">
          {action.label}
        </span>
      ) : showStatus ? (
        <span
          className={cn(
            "text-xs",
            signIn?.tone === "neutral"
              ? "text-muted-foreground"
              : ready && !signIn
                ? "text-green-600 dark:text-green-400"
                : "text-amber-600 dark:text-amber-500",
          )}
        >
          {signIn ? signIn.text : ready ? "Configured" : statusLabel}
        </span>
      ) : null}
    </>
  );
  return (
    <section className="flex flex-col gap-2">
      <h2 className="text-xs font-medium tracking-wide text-muted-foreground uppercase">
        Credential
      </h2>
      {action ? (
        <button
          type="button"
          {...action.control}
          className={cn(
            "flex w-full cursor-pointer items-center gap-3 rounded-xl border p-3 text-left transition-colors focus-visible:ring-3 focus-visible:ring-ring/50 focus-visible:outline-none",
            warning
              ? "border-amber-500/30 bg-amber-500/10 hover:bg-amber-500/15"
              : "border-border hover:bg-muted/50",
          )}
          onClick={action.onClick}
        >
          {body}
        </button>
      ) : (
        <div
          className={cn(
            "flex items-center gap-3 rounded-xl border p-3",
            warning ? "border-amber-500/30 bg-amber-500/10" : "border-border",
          )}
        >
          {body}
        </div>
      )}
    </section>
  );
}

export function startupPresentation(
  machine: string,
  acp: boolean,
  data: HarnessStartup | undefined,
) {
  return {
    update: acp ? `Update Omnigent on ${machine}` : `Update ${machine}`,
    missingClass: acp
      ? "text-xs text-amber-700 dark:text-amber-300"
      : "text-xs text-muted-foreground",
    hiddenArgs: acp && data?.session_mcp_servers != null,
  };
}
