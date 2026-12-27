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
import { Switch } from "@/components/ui/switch";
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
import type { ProjectConnectionDrafts } from "./useProjectConnectionDrafts";

function ConnectionModelsNote({ connectionId }: { connectionId: string }) {
  return (
    <p className="text-sm">
      Models come from the connection.{" "}
      <a
        className="underline"
        href={`/settings/connections#connection-${encodeURIComponent(connectionId)}`}
      >
        View connection
      </a>
    </p>
  );
}

function ToggleRow({
  label,
  hint,
  checked,
  onChange,
}: {
  label: string;
  hint: string;
  checked: boolean;
  onChange: (checked: boolean) => void;
}) {
  return (
    <label className="flex items-center justify-between gap-4">
      <span className="flex flex-col">
        <span className="font-medium text-ui">{label}</span>
        <span className="text-muted-foreground text-sm">{hint}</span>
      </span>
      <Switch aria-label={label} checked={checked} onCheckedChange={onChange} />
    </label>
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
  /** Managed connections the viewer can bind; `null` when the server offers none. */
  managed: ManagedConnection[] | null;
  draft: ProjectConnectionDraft;
  problem: string | null;
  set: (patch: Partial<ProjectConnectionDraft>) => void;
}) {
  const stored = readProjectConnection(config, family);
  const label = FAMILY_LABELS[family];
  const hostBinding = stored?.source === "harness-native";
  const options = (managed ?? []).filter((c) => c.harnesses.includes(family));
  const boundConnection = (managed ?? []).find((c) => c.id === stored?.connectionId);
  const boundMissing = stored?.connectionId != null && boundConnection === undefined;

  return (
    <div
      className="flex flex-col gap-3 rounded-lg border border-border p-3"
      data-testid={`project-connection-${family}`}
    >
      <div className="flex items-center justify-between gap-2">
        <span className="font-medium text-ui">{label}</span>
        <Badge variant="secondary" data-testid={`project-connection-${family}-current`}>
          {stored === null
            ? "No connection"
            : hostBinding
              ? "No longer supported"
              : `Uses: ${boundConnection?.name ?? (managed === null ? "a model connection" : "an unavailable connection")}`}
        </Badge>
      </div>

      {stored?.connectionId && <ConnectionModelsNote connectionId={stored.connectionId} />}
      <Select
        value={draft.choice}
        onValueChange={(v) => set({ choice: v as ProjectConnectionChoice })}
      >
        <SelectTrigger className="w-full" aria-label={`${label} connection source`}>
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          <SelectItem value="none">None</SelectItem>
          {hostBinding && (
            <SelectItem value="native">Harness configuration (no longer supported)</SelectItem>
          )}
          {managed !== null && <SelectItem value="managed">Model connection</SelectItem>}
        </SelectContent>
      </Select>

      {family === "copilot" && (
        <p className="text-muted-foreground text-sm" data-testid="project-connection-copilot-note">
          {COPILOT_CONNECTION_NOTE}
        </p>
      )}

      {draft.choice === "native" && (
        <p className="text-muted-foreground text-sm">
          Harness configuration is no longer supported.{" "}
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
              {boundMissing && stored?.connectionId && (
                <SelectItem value={stored.connectionId}>Unavailable connection</SelectItem>
              )}
            </SelectContent>
          </Select>
          {options.length === 0 && (
            <p className="text-muted-foreground text-sm">
              No model connection allows {label}. Create one in Settings › Model connections.
            </p>
          )}
          <p className="text-muted-foreground text-sm">
            Sessions use the connection&apos;s models and key. Their agent can read the key.
          </p>
        </>
      )}

      {draft.choice === "managed" && (
        <ToggleRow
          label="Require this connection"
          hint="New sessions don't start if this connection can't be used. Sessions that started without it stop at their next message or restart; start new ones."
          checked={draft.enforce}
          onChange={(enforce) => set({ enforce })}
        />
      )}

      {problem && <p className="text-muted-foreground text-sm">{problem}</p>}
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
  const { data: managed } = useManagedConnections(enabled && projectId !== null);
  if (!enabled || projectId === null) return null;
  return (
    <section className="flex flex-col gap-3" data-testid="project-connections">
      <div className="flex flex-col">
        <h3 className="font-medium text-ui">Model connections</h3>
        <span className="text-muted-foreground text-sm">
          Where this project's sessions get their model access, per harness. Saved with the dialog's
          Save.
        </span>
      </div>
      {CONNECTION_FAMILIES.map((family) => (
        <FamilyConnection
          key={family}
          family={family}
          config={config}
          managed={managed === undefined ? null : managed}
          draft={state.drafts[family]}
          problem={state.problems[family]}
          set={(patch) => state.setDraft(family, patch)}
        />
      ))}
    </section>
  );
}
