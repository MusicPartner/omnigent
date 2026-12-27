// Project settings Model connections: one block per harness family (Claude, Codex, Copilot) to change
// or clear the project's managed connection. Drafts live in `useProjectConnectionDrafts`; the
// dialog's Save writes them.

import { Badge } from "@/components/ui/badge";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Button } from "@/components/ui/button";
import { Switch } from "@/components/ui/switch";
import { ForkLoadFailed } from "@/components/ForkLoadFailed";
import { useConnectionsEnabled, useManagedConnections } from "@/hooks/useConnections";
import {
  CONNECTION_FAMILIES,
  COPILOT_CONNECTION_NOTE,
  FAMILY_LABELS,
  type ConnectionFamily,
  type ManagedConnection,
} from "@/lib/connectionsApi";
import {
  type ProjectConnectionChoice,
  type ProjectConnectionDraft,
  readProjectConnection,
} from "@/lib/connectionsForm";
import { ToggleRow } from "./ToggleRow";
import type { ProjectConnectionDrafts } from "./useProjectConnectionDrafts";

/** What sessions use of the chosen connection, and the way to it. */
function ConnectionUseNote({
  connection,
  family,
}: {
  connection: ManagedConnection;
  family: ConnectionFamily;
}) {
  return (
    <p className="text-muted-foreground text-sm">
      {connection.passthrough_families.includes(family)
        ? "Sessions use your own sign-in. This connection's key only tells the gateway who you are."
        : "Sessions use this connection's models and key. Their agent can read the key."}{" "}
      <a
        className="text-foreground underline"
        href={`/settings/connections#connection-${encodeURIComponent(connection.id)}`}
      >
        View connection
      </a>
    </p>
  );
}

function FamilyConnection({
  family,
  config,
  managed,
  draft,
  problem,
  set,
}: {
  family: ConnectionFamily;
  config: object | undefined;
  /** The loaded connections the viewer can choose; `null` when the server offers none. */
  managed: ManagedConnection[] | null;
  draft: ProjectConnectionDraft;
  problem: string | null;
  set: (patch: Partial<ProjectConnectionDraft>) => void;
}) {
  const stored = readProjectConnection(config, family);
  const label = FAMILY_LABELS[family];
  const hostBinding = stored?.source === "harness-native";
  const options = (managed ?? []).filter((c) => c.harnesses.includes(family));
  const chosen = options.find((c) => c.id === draft.connectionId);
  // The stored connection was deleted, isn't shared with the viewer or no longer allows the harness.
  const lostId =
    stored?.connectionId && !options.some((c) => c.id === stored.connectionId)
      ? stored.connectionId
      : null;
  const lost = lostId !== null && draft.connectionId === lostId;

  return (
    <div
      className="flex flex-col gap-3 rounded-lg border border-border p-3"
      data-testid={`project-connection-${family}`}
    >
      <div className="flex items-center justify-between gap-2">
        <span className="font-medium text-ui">{label}</span>
        {draft.choice !== "managed" && (
          <Badge variant="secondary" data-testid={`project-connection-${family}-current`}>
            {draft.choice === "none" ? "No connection" : "No longer supported"}
          </Badge>
        )}
      </div>

      <Select
        value={draft.choice}
        onValueChange={(v) => set({ choice: v as ProjectConnectionChoice })}
      >
        <SelectTrigger className="w-full" aria-label={`${label} connection source`}>
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          <SelectItem value="none">None</SelectItem>
          {hostBinding && <SelectItem value="native">Harness configuration</SelectItem>}
          {(managed !== null || draft.choice === "managed") && (
            <SelectItem value="managed">Model connection</SelectItem>
          )}
        </SelectContent>
      </Select>

      {family === "copilot" && (
        <p className="text-muted-foreground text-sm" data-testid="project-connection-copilot-note">
          {COPILOT_CONNECTION_NOTE}
        </p>
      )}

      {draft.choice === "native" && (
        <p className="text-muted-foreground text-sm">
          {stored?.enforce
            ? `New ${label} sessions can't start.`
            : `New ${label} sessions use the sign-in of their host.`}{" "}
          Choose a model connection, or None.
        </p>
      )}

      {draft.choice === "managed" && (
        <>
          <Select
            value={draft.connectionId}
            onValueChange={(connectionId) => set({ connectionId })}
          >
            <SelectTrigger className="w-full" aria-label={`${label} model connection`}>
              <SelectValue placeholder="Pick a connection" />
            </SelectTrigger>
            <SelectContent>
              {options.map((c) => (
                <SelectItem key={c.id} value={c.id}>
                  {c.name} ({c.scope})
                </SelectItem>
              ))}
              {lostId !== null && (
                <SelectItem value={lostId}>
                  {managed?.find((c) => c.id === lostId)?.name ?? "Unavailable connection"}
                </SelectItem>
              )}
            </SelectContent>
          </Select>
          {managed === null ? (
            <p className="text-muted-foreground text-sm">
              Model connections are not set up on this server. Ask your administrator.
            </p>
          ) : (
            (lost || options.length === 0) && (
              <p className="text-muted-foreground text-sm">
                {lost && `This connection can't be used for ${label} any more. `}
                {options.length > 0
                  ? "Choose another."
                  : `No model connection allows ${label}. Create one in Settings › Model connections.`}
              </p>
            )
          )}
          {chosen && <ConnectionUseNote connection={chosen} family={family} />}
        </>
      )}

      {draft.choice === "managed" && (
        <ToggleRow
          label="Require this connection"
          hint="New sessions don't start if this connection can't be used. Sessions that started without it stop at their next message or restart; start new ones."
        >
          <Switch
            aria-label="Require this connection"
            checked={draft.enforce}
            onCheckedChange={(enforce) => set({ enforce })}
          />
        </ToggleRow>
      )}

      {problem && options.length > 0 && <p className="text-muted-foreground text-sm">{problem}</p>}
    </div>
  );
}

/** Project settings Model connections section. Renders nothing when the flag is off or no project. */
export function ProjectConnectionsSection({
  projectId,
  config,
  state,
}: {
  projectId: string | null;
  config: object | undefined;
  /** The drafts from `useProjectConnectionDrafts`; the dialog's Save writes them. */
  state: ProjectConnectionDrafts;
}) {
  const enabled = useConnectionsEnabled();
  const query = useManagedConnections(enabled && projectId !== null);
  const managed = query.data;
  if (!enabled || projectId === null) return null;
  return (
    <section className="flex flex-col gap-3" data-testid="project-connections">
      <div className="flex flex-col">
        <h3 className="font-medium text-ui">Model connections</h3>
        <span className="text-muted-foreground text-sm">
          Where this project's sessions get their model access, per harness.
        </span>
      </div>
      {managed !== undefined ? (
        CONNECTION_FAMILIES.map((family) => (
          <FamilyConnection
            key={family}
            family={family}
            config={config}
            managed={managed}
            draft={state.drafts[family]}
            problem={state.problems[family]}
            set={(patch) => state.setDraft(family, patch)}
          />
        ))
      ) : query.isError ? (
        <ForkLoadFailed what="model connections">
          <Button
            type="button"
            variant="outline"
            size="sm"
            loading={query.isFetching}
            onClick={() => void query.refetch()}
          >
            Try again
          </Button>
        </ForkLoadFailed>
      ) : (
        <p className="text-muted-foreground text-sm">Loading connections…</p>
      )}
    </section>
  );
}
