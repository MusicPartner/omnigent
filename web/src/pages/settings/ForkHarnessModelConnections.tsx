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
} from "@/lib/forkCopilotAccount";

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
  return (
    <section className="mt-6 flex flex-col gap-2">
      <SectionHeading />
      <ul className="flex flex-col gap-2">
        {serving.map((connection) => (
          <li
            key={connection.id}
            className="flex flex-col gap-0.5 rounded-xl border border-border p-3"
          >
            <span className="text-ui font-medium">{connection.name}</span>
            <span className="text-xs text-muted-foreground">
              {connectionModeCopy(connection, account, host.name)}
            </span>
          </li>
        ))}
      </ul>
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
