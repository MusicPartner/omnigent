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
import { projectPickerModels } from "@/lib/pickerHarnessModels";
import type { ProjectConnectionDrafts } from "./useProjectConnectionDrafts";

export function ProjectModels({
  family,
  config,
  managed,
}: {
  family: ConnectionFamily;
  config?: object;
  managed: ManagedConnection[] | null;
}) {
  const models = projectPickerModels(config, family, managed);
  const id = readProjectConnection(config, family)?.connectionId;
  return (
    <section aria-label={`${FAMILY_LABELS[family]} models`} className="text-sm">
      <h4 className="font-medium">Models</h4>
      {models?.length ? (
        <ul>
          {models.map((m) => (
            <li key={m.id}>
              {m.displayName && m.displayName !== m.id ? `${m.displayName} (${m.id})` : m.id}
              {m.isDefault && " (default)"}
            </li>
          ))}
        </ul>
      ) : (
        "No models available"
      )}
      {id && (
        <a
          className="underline"
          href={`/settings/connections#connection-${encodeURIComponent(id)}`}
        >
          View connection
        </a>
      )}
    </section>
  );
}

/** What a project saved earlier can name instead of a managed connection. */
const HOST_REFERENCE: Partial<Record<ConnectionFamily, string>> = {
  codex: "a Codex profile",
  claude: "a Claude settings file",
};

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
              : `Bound: ${boundConnection?.name ?? (managed === null ? "managed connection" : "unavailable connection")}`}
        </Badge>
      </div>

      {stored && !hostBinding && (
        <ProjectModels family={family} config={config} managed={managed} />
      )}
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
          {managed !== null && <SelectItem value="managed">Managed connection</SelectItem>}
        </SelectContent>
      </Select>

      {family === "copilot" && (
        <p className="text-muted-foreground text-sm" data-testid="project-connection-copilot-note">
          {COPILOT_CONNECTION_NOTE}
        </p>
      )}

      {draft.choice === "native" && (
        <p className="text-muted-foreground text-sm">
          This project names {HOST_REFERENCE[family] ?? "a harness configuration"} on the host.
          Projects no longer support that.{" "}
          {stored?.enforce
            ? `New ${label} sessions are refused, because the project enforces it.`
            : `New ${label} sessions run on the host's own login.`}{" "}
          Choose a managed connection, or None to remove it.
        </p>
      )}

      {draft.choice === "managed" && (
        <>
          <Select
            value={draft.connectionId}
            onValueChange={(connectionId) => set({ connectionId })}
          >
            <SelectTrigger className="w-full" aria-label={`${label} managed connection`}>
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
              No managed connection allows {label}. Create one in Settings › Model connections.
            </p>
          )}
          <p className="text-muted-foreground text-sm">
            Models come from the connection; sessions use its key, which their agent can read.
          </p>
        </>
      )}

      {draft.choice === "managed" && (
        <ToggleRow
          label="Enforce"
          hint="Refuse to start a session rather than fall back to another credential."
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
