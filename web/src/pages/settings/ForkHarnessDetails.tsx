import { KeyRoundIcon, TriangleAlertIcon } from "lucide-react";
import { cn } from "@/lib/utils";
import { Button } from "@/components/ui/button";
import type { SignInStatus } from "@/lib/forkCopilotAccount";
import type { ReactNode } from "react";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { useSearchParams } from "@/lib/routing";
import { useHarnessStartup, type HarnessStartup, type Host } from "@/hooks/useHosts";
import type { InventoryHarness } from "@/hooks/useHarnessInventory";
import { startupMissingExecutableText, startupSourceText } from "@/lib/harnessStartupSource";
import { ApiError } from "@/lib/sessionsApi";
import { REPLACE_TOKEN } from "./search/catalog/forkHarnessMembers";
import { harnessRowEntries } from "./search/catalog/forkHarnessPages";
import { INVENTORY_COUNT_SEPARATOR, INVENTORY_KIND_LABELS } from "./search/catalog/harnesses";
import { settingsControlProps } from "./search/settingsControl";
import { SettingsItem } from "./search/SettingsItem";
import { useHarnessSetupSteps } from "@/lib/agentLabels";
import { useServerInfo } from "@/lib/CapabilitiesContext";
import { harnessAuthableOnHost } from "@/lib/harnessSetup";
import {
  copilotNeedsSignIn,
  copilotSwitch,
  forkCredentialCopy,
  isCopilotAccountHarness,
} from "@/lib/forkCopilotAccount";
import { harnessAccountKey } from "@/lib/nativeHarnessModes";
import { builtinHarness, type HarnessRow } from "@/lib/harnessRows";
import { useManagedConnections } from "@/hooks/useConnections";
import { harnessFixMode, type harnessStatus } from "@/lib/harnessFix";

// Where a family's rows come from, shown above each of its lists.
const SOURCE_NOTES: Partial<Record<InventoryHarness, string>> = {
  copilot: "From your Copilot configuration",
};

/** One list of a family's own inventory, under where it comes from if the family says so. */
export function FamilyList({
  family,
  children,
}: {
  family: InventoryHarness;
  children: ReactNode;
}) {
  const source = SOURCE_NOTES[family];
  return source ? <McpGroup title={source}>{children}</McpGroup> : children;
}

/** The MCP servers Omnigent passes an ACP harness, above its own; no other harness has any. */
export function PassedMcpServers({
  host,
  harness,
  ownFailed,
}: {
  host: Host;
  harness: string;
  /** The harness's own list below could not be loaded either. */
  ownFailed: boolean;
}) {
  const passes = harness.startsWith("acp:");
  const { error } = useHarnessStartup(host.host_id, harness, passes);
  // When both fail, the line below says it once for the tab; a 404 says something else.
  const saidBelow = ownFailed && error && !(error instanceof ApiError && error.status === 404);
  if (!passes || saidBelow) return null;
  return (
    <McpGroup title="MCP servers from Omnigent">
      <AcpMcpServers host={host} harness={harness} />
    </McpGroup>
  );
}

/** A labelled group of MCP servers, such as those Omnigent passes a harness. */
function McpGroup({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="mb-6 flex flex-col gap-2">
      <h3 className="text-ui font-medium">{title}</h3>
      {children}
    </section>
  );
}

/** A custom ACP agent's page: what Omnigent passes it, and its settings. */
export function AcpDetailPage({
  host,
  entry,
  status,
  header,
  settings,
}: {
  host: Host;
  entry: HarnessRow;
  status: ReturnType<typeof harnessStatus>;
  header: ReactNode;
  settings: ReactNode;
}) {
  const { detail } = harnessRowEntries(entry);
  // `?tab=settings` (the grid card's gear) opens on Settings, as it does on an inventory page.
  const [searchParams] = useSearchParams();
  const mcpCount = useHarnessStartup(host.host_id, entry.harness).data?.session_mcp_servers?.length;
  const settingsTab = searchParams.get("tab") === "settings" || !status.ready;
  return (
    <SettingsItem entry={detail}>
      {header}
      <Tabs defaultValue={settingsTab ? "settings" : "mcps"} className="mt-8 gap-4">
        <TabsList
          variant="line"
          className="w-full justify-start border-b border-border px-0"
          {...settingsControlProps(detail, "tab")}
        >
          <TabsTrigger value="mcps" className="flex-none">
            {INVENTORY_KIND_LABELS.mcps}
            {mcpCount === undefined ? null : `${INVENTORY_COUNT_SEPARATOR}${mcpCount}`}
          </TabsTrigger>
          <TabsTrigger value="settings" className="flex-none">
            Settings
          </TabsTrigger>
        </TabsList>
        <TabsContent value="mcps">
          <McpGroup title="MCP servers from Omnigent">
            <AcpMcpServers host={host} harness={entry.harness} />
          </McpGroup>
        </TabsContent>
        <TabsContent value="settings">{settings}</TabsContent>
      </Tabs>
    </SettingsItem>
  );
}

/** The MCP servers Omnigent passes this agent in `session/new`, from the host's launch settings. */
function AcpMcpServers({ host, harness }: { host: Host; harness: string }) {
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
  replaceToken: () => void,
) {
  const info = useServerInfo();
  const acp = entry.kind === "acp";
  const { data: startup } = useHarnessStartup(
    host?.host_id ?? "",
    entry.harness,
    !!host && acp && (status.ready || canFix),
  );
  const missingExecutable = acp && startup != null && !startup.resolved_path;
  const account = host?.harness_accounts?.[harnessAccountKey(entry.harness)];
  const loginCommand =
    useHarnessSetupSteps()[builtinHarness(entry.harness)]?.find((step) => step.kind === "auth")
      ?.command ?? null;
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
      })
    : null;
  const signIn: SignInStatus | null = missingExecutable
    ? { text: "Executable not found", tone: "warning" }
    : canSetup
      ? (forkCopy?.status ?? null)
      : null;
  // Under the conditions of the other harnesses' "Switch account".
  const switches =
    status.ready &&
    canFix &&
    !missingExecutable &&
    host?.harness_login_supported === true &&
    isCopilotAccountHarness(entry.harness);
  const { data: connections, isPending } = useManagedConnections(switches);
  const passing = connections?.find((row) => row.passthrough_families.includes("copilot"));
  const switching =
    switches && !isPending ? copilotSwitch(account, entry.harness, passing?.name) : null;
  // Copilot is ready without a sign-in, so its status doesn't ask for one.
  const canSignIn = switches && copilotNeedsSignIn(account, entry.harness);
  // Fork rows and the terminal Copilot show the fork's credential card.
  const forkPanel = entry.kind !== "native" || forkCopy !== null;
  return {
    entry,
    host,
    acp,
    signIn,
    missingExecutable,
    forkCopy,
    account,
    forkPanel,
    switching,
    canSwitch: switching?.blocked === false && !canSignIn,
    canSignIn,
    /** Opens the form for a new token, where the stored one is what sessions use. */
    replaceToken:
      switching?.replaceable && harnessAuthableOnHost(info, entry.harness, host)
        ? replaceToken
        : undefined,
  };
}

/** The name that `forkHarnessMembers` adds to the credential entry of Copilot's forms. */
type RowEntries = ReturnType<typeof harnessRowEntries>;
type WithReplaceToken = Omit<RowEntries, "credential"> & {
  credential: RowEntries["credential"] & {
    nameAlternatives: { credentialAction: { replaceToken: string } };
  };
};

/** What the page's native Credential card would show, for the fork rows' card to start from. */
interface NativeCredential {
  label: string;
  description: string;
  ready: boolean;
  /** The harness needs a credential. */
  warning: boolean;
  showStatus: boolean;
  statusLabel: string;
  action?: { label: string; onClick: () => void };
}

/** Where a fork row's login comes from, in the words its account reports. */
export function CredentialPanel({
  label,
  description: nativeDescription,
  ready: harnessReady,
  warning: credentialProblem,
  showStatus: statusOffered,
  statusLabel,
  action,
  entry,
  host,
  account,
  forkCopy,
  missingExecutable,
  switching,
  canSignIn,
  replaceToken,
}: NativeCredential & ReturnType<typeof useDetails>) {
  const { credential } = harnessRowEntries(entry) as WithReplaceToken;
  const expired = credentialProblem && account?.expired === true;
  const description =
    expired || !forkCopy || (credentialProblem && isCopilotAccountHarness(entry.harness)) ? (
      nativeDescription
    ) : forkCopy.command && host ? (
      <>
        {forkCopy.description} <code>{forkCopy.command}</code> on {host.name}.
      </>
    ) : (
      forkCopy.description
    );
  const ready = harnessReady && !missingExecutable;
  // The page's status line or this card's title already says what is wrong with a sign-in.
  const unsaid = !credentialProblem && !(harnessReady && forkCopy?.status);
  const showStatus = statusOffered && unsaid && !(harnessReady && missingExecutable);
  const warning = credentialProblem;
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
        {forkCopy?.details?.map((line) => (
          <span key={line} className="text-xs text-muted-foreground">
            {line}
          </span>
        ))}
        {switching?.reason && (
          <span className="text-xs text-muted-foreground">{switching.reason}</span>
        )}
      </span>
      {switching?.blocked && !action ? (
        <span className="flex shrink-0 flex-col gap-1.5">
          {replaceToken && (
            <Button
              size="sm"
              {...settingsControlProps(credential, "credentialAction", {
                alternative: "replaceToken",
              })}
              onClick={replaceToken}
            >
              {REPLACE_TOKEN}
            </Button>
          )}
          <Button
            size="sm"
            disabled
            variant={replaceToken ? "outline" : undefined}
            {...settingsControlProps(credential, "credentialAction", { alternative: "switch" })}
          >
            {credential.nameAlternatives.credentialAction.switch}
          </Button>
        </span>
      ) : action ? (
        <span className="inline-flex h-7 shrink-0 items-center justify-center rounded-[var(--radius-md)] bg-primary px-2.5 text-ui text-primary-foreground">
          {action.label}
        </span>
      ) : showStatus ? (
        <span
          className={cn(
            "text-xs",
            ready ? "text-green-600 dark:text-green-400" : "text-amber-600 dark:text-amber-500",
          )}
        >
          {ready ? "Configured" : statusLabel}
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
          {...settingsControlProps(
            credential,
            "credentialAction",
            expired
              ? { alternative: "signInAgain" }
              : harnessReady && !canSignIn
                ? { alternative: "switch" }
                : undefined,
          )}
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

/** The launch settings' wording for one harness; its host's report fills in the last two. */
export function startupText(
  harness: string,
  machine: string,
  acp: boolean | undefined,
  data: HarnessStartup | undefined,
) {
  return {
    hiddenArgs:
      acp && data?.session_mcp_servers != null
        ? " (values not shown)"
        : `. Update ${machine} to view values.`,
    source: data && startupSourceText(harness, machine, data),
    missing: data && startupMissingExecutableText(harness, data),
  };
}
