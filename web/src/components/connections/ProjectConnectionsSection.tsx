// Project settings Model connections: one block per harness family (Claude, Codex, Copilot) to change
// or clear the project's binding. Copilot binds only managed connections. Drafts live in
// `useProjectConnectionDrafts`; the dialog's Save writes them.

import { Badge } from "@/components/ui/badge";
import { Input } from "@/components/ui/input";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Switch } from "@/components/ui/switch";
import { Textarea } from "@/components/ui/textarea";
import { useConnectionsEnabled, useManagedConnections } from "@/hooks/useConnections";
import {
  CONNECTION_FAMILIES,
  COPILOT_CONNECTION_NOTE,
  FAMILY_LABELS,
  MANAGED_ONLY_FAMILIES,
  type ConnectionFamily,
  type ManagedConnection,
} from "@/lib/connectionsApi";
import {
  type ProjectConnectionChoice,
  type ProjectConnectionDraft,
  parseModelIds,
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
      ) : id ? (
        "No models available"
      ) : (
        "From harness configuration"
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

const NO_DEFAULT = "__none__";

const REFERENCE_COPY: Partial<
  Record<ConnectionFamily, { label: string; hint: string; placeholder: string }>
> = {
  codex: {
    label: "Codex profile",
    hint: "Name of a profile in the host's Codex config.toml.",
    placeholder: "team-a",
  },
  claude: {
    label: "Claude settings file",
    hint: "Path of a Claude Code settings file on the host. Keys are never stored in the project.",
    placeholder: "/path/to/settings.json",
  },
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
  const copy = REFERENCE_COPY[family];
  const managedOnly = MANAGED_ONLY_FAMILIES.has(family);
  const options = (managed ?? []).filter((c) => c.harnesses.includes(family));

  const modelIds = parseModelIds(draft.modelsText);
  const boundConnection = (managed ?? []).find((c) => c.id === stored?.connectionId);
  const boundMissing = stored?.connectionId != null && boundConnection === undefined;

  return (
    <div
      className="flex flex-col gap-3 rounded-lg border border-border p-3"
      data-testid={`project-connection-${family}`}
      // Enter in a field must not submit the surrounding project settings form.
      onKeyDown={(e) => {
        if (e.key === "Enter" && e.target instanceof HTMLInputElement) e.preventDefault();
      }}
    >
      <div className="flex items-center justify-between gap-2">
        <span className="font-medium text-ui">{label}</span>
        <Badge variant="secondary" data-testid={`project-connection-${family}-current`}>
          {stored === null
            ? "No connection"
            : stored.source === "managed"
              ? `Bound: ${boundConnection?.name ?? (managed === null ? "managed connection" : "unavailable connection")}`
              : "Bound: harness configuration"}
        </Badge>
      </div>

      {stored && <ProjectModels family={family} config={config} managed={managed} />}
      <Select
        value={draft.choice}
        onValueChange={(v) => set({ choice: v as ProjectConnectionChoice })}
      >
        <SelectTrigger className="w-full" aria-label={`${label} connection source`}>
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          <SelectItem value="none">None</SelectItem>
          {!managedOnly && <SelectItem value="native">The harness's own configuration</SelectItem>}
          {managed !== null && <SelectItem value="managed">Managed connection</SelectItem>}
        </SelectContent>
      </Select>

      {family === "copilot" && (
        <p className="text-muted-foreground text-sm" data-testid="project-connection-copilot-note">
          {COPILOT_CONNECTION_NOTE}
        </p>
      )}

      {draft.choice === "native" && copy && (
        <>
          <label className="flex flex-col gap-1.5">
            <span className="flex flex-col">
              <span className="font-medium text-ui">{copy.label}</span>
              <span className="text-muted-foreground text-sm">{copy.hint}</span>
            </span>
            <Input
              value={draft.reference}
              placeholder={copy.placeholder}
              onChange={(e) => set({ reference: e.target.value })}
            />
          </label>
          <label className="flex flex-col gap-1.5">
            <span className="flex flex-col">
              <span className="font-medium text-ui">Models</span>
              <span className="text-muted-foreground text-sm">
                Optional, one id per line. Leave empty to take them from the{" "}
                {family === "codex" ? "profile" : "settings file"}.
              </span>
            </span>
            <Textarea
              rows={2}
              value={draft.modelsText}
              onChange={(e) => set({ modelsText: e.target.value })}
            />
          </label>
          {modelIds.length > 0 && (
            <Select
              value={draft.defaultModel ?? NO_DEFAULT}
              onValueChange={(v) => set({ defaultModel: v === NO_DEFAULT ? null : v })}
            >
              <SelectTrigger className="w-full" aria-label={`${label} default model`}>
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value={NO_DEFAULT}>First listed model</SelectItem>
                {modelIds.map((id) => (
                  <SelectItem key={id} value={id}>
                    {id}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          )}
          <ToggleRow
            label="Isolate config"
            hint="Give each session its own harness config folder, without your login files."
            checked={draft.isolateConfig}
            onChange={(isolateConfig) => set({ isolateConfig })}
          />
        </>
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

      {draft.choice !== "none" && (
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
