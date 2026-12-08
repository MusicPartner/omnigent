// Project settings › Connections: one block per harness family (Claude, Codex) showing the
// project's binding and letting its owner change or clear it. Each block saves on its own
// through the project connection routes, not through the dialog's Save.

import { useEffect, useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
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
import {
  useChangeProjectConnection,
  useConnectionsEnabled,
  useManagedConnections,
} from "@/hooks/useConnections";
import {
  CONNECTION_FAMILIES,
  FAMILY_LABELS,
  type ConnectionFamily,
  type ManagedConnection,
} from "@/lib/connectionsApi";
import {
  type ProjectConnectionChoice,
  type ProjectConnectionDraft,
  buildProjectConnectionBody,
  draftFromProjectConnection,
  parseModelIds,
  projectConnectionProblem,
  readProjectConnection,
} from "@/lib/connectionsForm";

const NO_DEFAULT = "__none__";

const REFERENCE_COPY: Record<
  ConnectionFamily,
  { label: string; hint: string; placeholder: string }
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

function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : "Something went wrong.";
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
  projectId,
  family,
  config,
  managed,
}: {
  projectId: string;
  family: ConnectionFamily;
  config: object | undefined;
  /** Managed connections the viewer can bind; `null` when the server offers none. */
  managed: ManagedConnection[] | null;
}) {
  const stored = readProjectConnection(config, family);
  const [draft, setDraft] = useState<ProjectConnectionDraft>(() =>
    draftFromProjectConnection(stored, family),
  );
  const change = useChangeProjectConnection();
  const label = FAMILY_LABELS[family];
  const copy = REFERENCE_COPY[family];
  const options = (managed ?? []).filter((c) => c.harnesses.includes(family));
  const problem = projectConnectionProblem(draft);
  const set = (patch: Partial<ProjectConnectionDraft>) =>
    setDraft((prev) => ({ ...prev, ...patch }));

  // Follow the stored binding after a save or a change from elsewhere.
  const storedKey = JSON.stringify(stored);
  useEffect(() => {
    setDraft(draftFromProjectConnection(readProjectConnection(config, family), family));
    // `storedKey` is the config's binding for this family; `config` itself changes too often.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [storedKey, family]);

  const onError = (error: unknown) => toast.error(errorMessage(error));
  const save = () => {
    if (draft.choice === "none") {
      if (stored === null) return;
      change.mutate(
        { projectId, family, body: null },
        { onSuccess: () => toast.success(`${label} connection cleared`), onError },
      );
      return;
    }
    if (problem) return;
    change.mutate(
      { projectId, family, body: buildProjectConnectionBody(draft, family) },
      { onSuccess: () => toast.success(`${label} connection saved`), onError },
    );
  };

  const modelIds = parseModelIds(draft.modelsText);
  const boundMissing =
    stored?.connectionId != null && !(managed ?? []).some((c) => c.id === stored.connectionId);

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
        <span
          className="text-muted-foreground text-sm"
          data-testid={`project-connection-${family}-current`}
        >
          {stored === null
            ? "No connection"
            : stored.source === "managed"
              ? "Managed connection"
              : `Harness configuration: ${(family === "codex" ? stored.codexProfile : stored.claudeSettings) ?? ""}`}
        </span>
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
          <SelectItem value="native">The harness's own configuration</SelectItem>
          {managed !== null && <SelectItem value="managed">A managed connection</SelectItem>}
        </SelectContent>
      </Select>

      {draft.choice === "native" && (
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
              No managed connection allows {label}. Create one in Settings › Connections.
            </p>
          )}
          <p className="text-muted-foreground text-sm">
            Models come from the connection; sessions use its key without seeing it.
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

      <div className="flex justify-end gap-2">
        {stored !== null && (
          <Button
            type="button"
            variant="ghost"
            size="sm"
            disabled={change.isPending}
            onClick={() =>
              change.mutate(
                { projectId, family, body: null },
                { onSuccess: () => toast.success(`${label} connection cleared`), onError },
              )
            }
          >
            Clear
          </Button>
        )}
        <Button
          type="button"
          size="sm"
          loading={change.isPending}
          disabled={draft.choice === "none" ? stored === null : problem !== null}
          onClick={save}
        >
          Save {label}
        </Button>
      </div>
      {draft.choice !== "none" && problem && (
        <p className="text-muted-foreground text-sm">{problem}</p>
      )}
    </div>
  );
}

/**
 * The Connections section of project settings. Renders nothing while the release flag is
 * off or for a folder with no stored project yet (`projectId` is `null`).
 */
export function ProjectConnectionsSection({
  projectId,
  config,
}: {
  projectId: string | null;
  config: object | undefined;
}) {
  const enabled = useConnectionsEnabled();
  const { data: managed } = useManagedConnections(enabled && projectId !== null);
  if (!enabled || projectId === null) return null;
  return (
    <section className="flex flex-col gap-3" data-testid="project-connections">
      <div className="flex flex-col">
        <h3 className="font-medium text-ui">Connections</h3>
        <span className="text-muted-foreground text-sm">
          Where this project's sessions get their model access, per harness. Changes here save
          immediately.
        </span>
      </div>
      {CONNECTION_FAMILIES.map((family) => (
        <FamilyConnection
          key={family}
          projectId={projectId}
          family={family}
          config={config}
          managed={managed === undefined ? null : managed}
        />
      ))}
    </section>
  );
}
