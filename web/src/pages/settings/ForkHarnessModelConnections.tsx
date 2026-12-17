// The Model connections section of a Copilot or ACP harness page (fork feature). Copilot lists the
// managed connections that serve it, with each one's mode on this machine; an ACP agent gets one
// line, since connections don't serve it. Native Claude and Codex pages don't render it.

import { useConnectionsEnabled, useManagedConnections } from "@/hooks/useConnections";
import type { Host } from "@/hooks/useHosts";
import { harnessAccountKey } from "@/lib/nativeHarnessModes";
import {
  ACP_MODEL_CONNECTIONS_NOTE,
  connectionModeCopy,
  connectionServesCopilot,
  isCopilotAccountHarness,
  passthroughCredentialNote,
} from "@/lib/forkCopilotAccount";
import { cn } from "@/lib/utils";

function SectionHeading() {
  return (
    <h2 className="text-xs font-medium tracking-wide text-muted-foreground uppercase">
      Model connections
    </h2>
  );
}

/** The Copilot harnesses' connections: each one that serves Copilot, with its mode on this host. */
function CopilotModelConnections({ harness, host }: { harness: string; host: Host }) {
  const enabled = useConnectionsEnabled();
  const { data, isPending, isError } = useManagedConnections(enabled);
  const account = host.harness_accounts?.[harnessAccountKey(harness)];

  if (!enabled || data === null) {
    return <StatusLine text="Model connections aren't available on this server." />;
  }
  if (isError) return <StatusLine text="Couldn't load model connections." />;
  if (isPending) return <StatusLine text="Loading model connections…" />;
  const serving = data.filter(connectionServesCopilot);
  if (serving.length === 0) return <StatusLine text="No model connections serve Copilot." />;
  const passthroughNote = serving.some((connection) =>
    connection.passthrough_families.includes("copilot"),
  )
    ? passthroughCredentialNote(account)
    : null;
  return (
    <section className="mt-6 flex flex-col gap-2">
      <SectionHeading />
      <ul className="flex flex-col gap-2">
        {serving.map((connection) => {
          const mode = connectionModeCopy(connection, account, host.name);
          return (
            <li
              key={connection.id}
              className={cn(
                "flex flex-col gap-0.5 rounded-xl border p-3",
                mode.warning ? "border-amber-500/30 bg-amber-500/10" : "border-border",
              )}
            >
              <span className="text-ui font-medium">{connection.name}</span>
              <span
                className={cn(
                  "text-xs",
                  mode.warning ? "text-amber-700 dark:text-amber-300" : "text-muted-foreground",
                )}
              >
                {mode.text}
              </span>
            </li>
          );
        })}
      </ul>
      {passthroughNote && <p className="text-xs text-muted-foreground">{passthroughNote}</p>}
    </section>
  );
}

function StatusLine({ text }: { text: string }) {
  return (
    <section className="mt-6 flex flex-col gap-2">
      <SectionHeading />
      <p className="text-ui text-muted-foreground">{text}</p>
    </section>
  );
}

/** The Model connections section of a harness page; `null` for the native Claude and Codex pages. */
export function ModelConnectionsSection({
  harness,
  acp,
  host,
}: {
  harness: string;
  acp: boolean;
  host: Host;
}) {
  if (isCopilotAccountHarness(harness)) {
    return <CopilotModelConnections harness={harness} host={host} />;
  }
  if (!acp) return null;
  return <StatusLine text={ACP_MODEL_CONNECTIONS_NOTE} />;
}
