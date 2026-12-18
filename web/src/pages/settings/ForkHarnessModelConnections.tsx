// The Model connections section of a Copilot or ACP harness page (fork feature). Copilot lists the
// managed connections that serve it, with each one's mode on this machine; an ACP agent gets one
// line, since connections don't serve it. Native Claude and Codex pages don't render it.

import { useConnectionsEnabled, useManagedConnections } from "@/hooks/useConnections";
import type { Host } from "@/hooks/useHosts";
import { harnessAccountKey } from "@/lib/nativeHarnessModes";
import {
  ACP_MODEL_CONNECTIONS_NOTE,
  COPILOT_LOGIN_COMMAND,
  connectionModeCopy,
  connectionServesCopilot,
  isCopilotAccountHarness,
} from "@/lib/forkCopilotAccount";
import { Link } from "@/lib/routing";
import { cn } from "@/lib/utils";
import type { ReactNode } from "react";

function SectionHeading() {
  return (
    <h2 className="text-xs font-medium tracking-wide text-muted-foreground uppercase">
      Model connections
    </h2>
  );
}

export function useCopilotModelConnections(harness: string, host: Host | null) {
  const enabled = useConnectionsEnabled();
  const active = enabled && host !== null && isCopilotAccountHarness(harness);
  const { data, isPending, isError } = useManagedConnections(active);
  const serving = active && !isError ? (data?.filter(connectionServesCopilot) ?? []) : [];
  const account = host?.harness_accounts?.[harnessAccountKey(harness)];
  return {
    message:
      !enabled || data === null
        ? "Model connections aren't available on this server."
        : isError
          ? "Couldn't load model connections."
          : isPending
            ? "Loading model connections…"
            : null,
    keyConnection: serving.find(
      (connection) => !connection.passthrough_families.includes("copilot"),
    )?.name,
    rows: host
      ? serving.map((connection) => ({
          id: connection.id,
          name: connection.name,
          mode: connectionModeCopy(connection, account, host.name),
        }))
      : [],
  };
}

/** The connection list and the status of each connection on this machine. */
function CopilotModelConnections({ message, rows }: ReturnType<typeof useCopilotModelConnections>) {
  if (message) return <StatusLine text={message} />;
  if (rows.length === 0) {
    return (
      <StatusLine
        text={
          <>
            No model connections serve Copilot. Go to{" "}
            <Link className="underline" to="/settings/connections">
              Settings &gt; Model connections
            </Link>{" "}
            to set one up.
          </>
        }
      />
    );
  }
  return (
    <section className="mt-6 flex flex-col gap-2">
      <SectionHeading />
      <ul className="flex flex-col gap-2">
        {rows.map(({ id, name, mode }) => (
          <li
            key={id}
            className={cn(
              "flex flex-col gap-0.5 rounded-xl border p-3",
              mode.warning ? "border-amber-500/30 bg-amber-500/10" : "border-border",
            )}
          >
            <span className="text-ui font-medium">{name}</span>
            <span
              className={cn(
                "text-xs",
                mode.warning ? "text-amber-700 dark:text-amber-300" : "text-muted-foreground",
              )}
            >
              {mode.text}
              {mode.signIn && (
                <>
                  {" "}
                  Sign in{mode.signIn === "again" ? " again" : ""} with{" "}
                  <code>{COPILOT_LOGIN_COMMAND}</code>, or use a connection with an inference API
                  key.
                </>
              )}
            </span>
          </li>
        ))}
      </ul>
    </section>
  );
}

function StatusLine({ text }: { text: ReactNode }) {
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
  connections,
}: {
  harness: string;
  acp: boolean;
  connections: ReturnType<typeof useCopilotModelConnections>;
}) {
  if (isCopilotAccountHarness(harness)) {
    return <CopilotModelConnections {...connections} />;
  }
  if (!acp) return null;
  return <StatusLine text={ACP_MODEL_CONNECTIONS_NOTE} />;
}
