// Settings › Connections: the viewer's managed connections (and the shared ones), with
// create, edit and delete. Keys are write-only: the stored key shows masked and is only
// ever replaced, never read back.

import { PencilIcon, PlusIcon, Trash2Icon } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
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
import { SettingsGroup } from "@/components/SettingsGroup";
import {
  useCanManageShared,
  useConnectionsEnabled,
  useCreateManagedConnection,
  useDeleteManagedConnection,
  useManagedConnections,
  useUpdateManagedConnection,
} from "@/hooks/useConnections";
import {
  CONNECTION_BACKENDS,
  CONNECTION_FAMILIES,
  COPILOT_CONNECTION_NOTE,
  FAMILY_LABELS,
  type ConnectionBackend,
  type ManagedConnection,
} from "@/lib/connectionsApi";
import {
  type ManagedConnectionDraft,
  buildCreateBody,
  buildPatchBody,
  draftFromConnection,
  emptyManagedDraft,
  gatewayHostChanged,
  managedDraftProblem,
  parseModelIds,
} from "@/lib/connectionsForm";

function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : "Something went wrong.";
}

function Row({
  label,
  hint,
  htmlFor,
  children,
}: {
  label: string;
  hint?: string;
  htmlFor?: string;
  children: React.ReactNode;
}) {
  return (
    <div className="flex flex-col gap-1.5">
      <label htmlFor={htmlFor} className="flex flex-col">
        <span className="font-medium text-ui">{label}</span>
        {hint && <span className="text-muted-foreground text-sm">{hint}</span>}
      </label>
      {children}
    </div>
  );
}

/**
 * A write-only key field. While a key is stored it shows the mask and a "Replace key"
 * action; typing a new key replaces it, and the stored key is never shown.
 */
export function SecretField({
  id,
  label,
  hint,
  masked,
  value,
  onChange,
  onRemove,
  removed = false,
}: {
  id: string;
  label: string;
  hint?: string;
  /** The stored key's mask, or `null` when none is stored (or on create). */
  masked: string | null;
  value: string;
  onChange: (value: string) => void;
  /** Offered for an optional key that is stored. */
  onRemove?: (removed: boolean) => void;
  removed?: boolean;
}) {
  const [replacing, setReplacing] = useState(false);
  const showInput = masked === null || replacing;
  return (
    <Row label={label} hint={hint} htmlFor={id}>
      {showInput ? (
        <div className="flex items-center gap-2">
          <Input
            id={id}
            type="password"
            autoComplete="off"
            value={value}
            onChange={(e) => onChange(e.target.value)}
            placeholder={masked === null ? "" : "New key"}
          />
          {masked !== null && (
            <Button
              type="button"
              variant="ghost"
              size="sm"
              onClick={() => {
                setReplacing(false);
                onChange("");
              }}
            >
              Cancel
            </Button>
          )}
        </div>
      ) : (
        <div className="flex items-center gap-2">
          <code
            className={`rounded bg-muted px-2 py-1 text-sm ${removed ? "line-through" : ""}`}
            data-testid={`${id}-masked`}
          >
            {masked}
          </code>
          <Button type="button" variant="outline" size="sm" onClick={() => setReplacing(true)}>
            Replace key
          </Button>
          {onRemove && (
            <Button type="button" variant="ghost" size="sm" onClick={() => onRemove(!removed)}>
              {removed ? "Keep key" : "Remove key"}
            </Button>
          )}
        </div>
      )}
    </Row>
  );
}

function ManagedConnectionForm({
  connection,
  canShare,
  onDone,
}: {
  /** The connection being edited; absent when creating. */
  connection?: ManagedConnection;
  canShare: boolean;
  onDone: () => void;
}) {
  const create = useCreateManagedConnection();
  const update = useUpdateManagedConnection();
  const [draft, setDraft] = useState<ManagedConnectionDraft>(() =>
    connection ? draftFromConnection(connection) : emptyManagedDraft(),
  );
  const set = <K extends keyof ManagedConnectionDraft>(key: K, value: ManagedConnectionDraft[K]) =>
    setDraft((prev) => ({ ...prev, [key]: value }));
  const mode = connection ? "edit" : "create";
  const problem = managedDraftProblem(draft, mode, connection);
  // Another gateway host gets neither stored key: the user enters its own.
  const keysReset = connection !== undefined && gatewayHostChanged(connection, draft);
  const pending = create.isPending || update.isPending;
  const modelIds = parseModelIds(draft.modelsText);

  const submit = () => {
    if (problem) return;
    const onSuccess = () => {
      toast.success(connection ? "Connection saved" : "Connection created");
      onDone();
    };
    const onError = (error: unknown) => toast.error(errorMessage(error));
    if (connection) {
      update.mutate(
        { id: connection.id, body: buildPatchBody(draft, connection) },
        { onSuccess, onError },
      );
    } else {
      create.mutate(buildCreateBody(draft), { onSuccess, onError });
    }
  };

  return (
    <form
      className="flex flex-col gap-4"
      data-testid="managed-connection-form"
      onSubmit={(e) => {
        e.preventDefault();
        submit();
      }}
    >
      <Row
        label="Name"
        hint="How this connection is listed when you bind it to a project."
        htmlFor="mc-name"
      >
        <Input id="mc-name" value={draft.name} onChange={(e) => set("name", e.target.value)} />
      </Row>
      <Row
        label="Gateway URL"
        hint="Base URL of the gateway, for example https://gateway.example.com"
        htmlFor="mc-url"
      >
        <Input
          id="mc-url"
          value={draft.gatewayUrl}
          onChange={(e) => set("gatewayUrl", e.target.value)}
        />
      </Row>
      <div className="grid gap-4 sm:grid-cols-2">
        <Row
          label="Backend"
          hint="generic fits any gateway that speaks the harness's API; pick litellm or archestra for those products."
          htmlFor="mc-backend"
        >
          <Select
            value={draft.backend}
            onValueChange={(v) => set("backend", v as ConnectionBackend)}
          >
            <SelectTrigger id="mc-backend" className="w-full">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {CONNECTION_BACKENDS.map((backend) => (
                <SelectItem key={backend} value={backend}>
                  {backend}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </Row>
        <Row label="Route" hint="Optional path added to the URL, such as /v1" htmlFor="mc-route">
          <Input id="mc-route" value={draft.route} onChange={(e) => set("route", e.target.value)} />
        </Row>
      </div>
      <SecretField
        id="mc-api-key"
        label="API key"
        hint={
          keysReset
            ? "The gateway is on another host: enter the API key for that gateway."
            : "Stored encrypted on the server. It is never shown again."
        }
        masked={keysReset ? null : (connection?.api_key ?? null)}
        value={draft.apiKey}
        onChange={(v) => set("apiKey", v)}
      />
      <SecretField
        id="mc-budget-key"
        label="Budget key (optional)"
        hint="Used only to read spend. Never sent to a harness."
        masked={keysReset ? null : (connection?.budget_key ?? null)}
        value={draft.budgetKey}
        onChange={(v) => set("budgetKey", v)}
        onRemove={(removed) => set("clearBudgetKey", removed)}
        removed={draft.clearBudgetKey}
      />
      <Row
        label="Models"
        hint="One model id per line. Leave empty to let the harness choose."
        htmlFor="mc-models"
      >
        <Textarea
          id="mc-models"
          rows={3}
          value={draft.modelsText}
          onChange={(e) => set("modelsText", e.target.value)}
        />
      </Row>
      {modelIds.length > 0 && (
        <Row label="Default model" htmlFor="mc-default-model">
          <Select
            value={draft.defaultModel ?? "__none__"}
            onValueChange={(v) => set("defaultModel", v === "__none__" ? null : v)}
          >
            <SelectTrigger id="mc-default-model" className="w-full">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="__none__">No default</SelectItem>
              {modelIds.map((id) => (
                <SelectItem key={id} value={id}>
                  {id}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </Row>
      )}
      {modelIds.length > 0 && (
        <ul className="flex flex-wrap gap-2" aria-label="Models" data-testid="mc-model-list">
          {modelIds.map((id) => (
            <li key={id} className="flex items-center gap-1.5 text-ui">
              <code className="rounded bg-muted px-2 py-1 text-sm">{id}</code>
              {id === draft.defaultModel && <Badge variant="secondary">default</Badge>}
            </li>
          ))}
        </ul>
      )}
      <Row label="Harnesses" hint="Which harnesses a project may use this connection with.">
        <div className="flex gap-4">
          {CONNECTION_FAMILIES.map((family) => (
            <label key={family} className="flex items-center gap-2 text-ui">
              <Checkbox
                checked={draft.harnesses.includes(family)}
                onCheckedChange={(checked) =>
                  set(
                    "harnesses",
                    checked === true
                      ? [...draft.harnesses, family]
                      : draft.harnesses.filter((f) => f !== family),
                  )
                }
              />
              {FAMILY_LABELS[family]}
            </label>
          ))}
        </div>
        {draft.harnesses.includes("copilot") && (
          <p className="text-muted-foreground text-sm" data-testid="copilot-connection-note">
            {COPILOT_CONNECTION_NOTE}
          </p>
        )}
      </Row>
      {canShare && !connection && (
        <label className="flex items-center justify-between gap-4">
          <span className="flex flex-col">
            <span className="font-medium text-ui">Shared with everyone</span>
            <span className="text-muted-foreground text-sm">
              Every user's projects can bind a shared connection. Only admins can create one.
            </span>
          </span>
          <Switch
            aria-label="Shared with everyone"
            checked={draft.shared}
            onCheckedChange={(checked) => set("shared", checked)}
          />
        </label>
      )}
      {problem && <p className="text-muted-foreground text-sm">{problem}</p>}
      <div className="sticky bottom-0 z-10 -mx-4 -mb-4 flex justify-end gap-2 rounded-b-xl border-t border-border bg-card px-4 py-4">
        <Button type="button" variant="ghost" onClick={onDone} disabled={pending}>
          Cancel
        </Button>
        <Button type="submit" loading={pending} disabled={problem !== null}>
          {connection ? "Save" : "Create"}
        </Button>
      </div>
    </form>
  );
}

function ConnectionRow({
  connection,
  canChange,
  onEdit,
}: {
  connection: ManagedConnection;
  canChange: boolean;
  onEdit: () => void;
}) {
  const remove = useDeleteManagedConnection();
  const [confirming, setConfirming] = useState(false);
  return (
    <li
      className="flex items-start justify-between gap-4 py-3"
      data-testid={`managed-connection-${connection.id}`}
    >
      <div className="flex min-w-0 flex-col">
        <span className="flex items-center gap-2 font-medium text-ui">
          {connection.name}
          <Badge variant={connection.scope === "shared" ? "secondary" : "outline"}>
            {connection.scope === "shared" ? "Shared" : "Personal"}
          </Badge>
        </span>
        <span className="truncate text-muted-foreground text-sm">
          {connection.gateway_url}
          {connection.route}
        </span>
        <span className="text-muted-foreground text-sm">
          {connection.harnesses.map((f) => FAMILY_LABELS[f]).join(", ")} · key{" "}
          <code>{connection.api_key ?? "none"}</code>
          {connection.budget_key ? (
            <>
              {" "}
              · budget key <code>{connection.budget_key}</code>
            </>
          ) : null}
        </span>
      </div>
      {canChange && (
        <div className="flex shrink-0 gap-1">
          <Button type="button" variant="ghost" size="xs" onClick={onEdit}>
            <PencilIcon /> Edit
          </Button>
          <Button type="button" variant="ghost" size="xs" onClick={() => setConfirming(true)}>
            <Trash2Icon /> Delete
          </Button>
        </div>
      )}
      <Dialog
        open={confirming}
        onOpenChange={(open) => {
          if (!open && !remove.isPending) setConfirming(false);
        }}
      >
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Delete {connection.name}?</DialogTitle>
            <DialogDescription>
              Projects bound to this connection lose their model access. This cannot be undone.
            </DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button
              type="button"
              variant="ghost"
              onClick={() => setConfirming(false)}
              disabled={remove.isPending}
            >
              Cancel
            </Button>
            <Button
              type="button"
              variant="destructive"
              loading={remove.isPending}
              onClick={() =>
                remove.mutate(connection.id, {
                  onSuccess: () => {
                    setConfirming(false);
                    toast.success("Connection deleted");
                  },
                  onError: (error) => toast.error(errorMessage(error)),
                })
              }
            >
              Delete connection
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </li>
  );
}

/** The Connections settings page. Renders nothing while the release flag is off. */
export function ManagedConnectionsSettings() {
  const enabled = useConnectionsEnabled();
  const canShare = useCanManageShared();
  const { data, isLoading, isError, error } = useManagedConnections(enabled);
  const [editing, setEditing] = useState<ManagedConnection | "new" | null>(null);
  if (!enabled) return null;

  let body: React.ReactNode;
  if (isLoading) {
    body = <p className="text-muted-foreground text-sm">Loading connections…</p>;
  } else if (isError) {
    body = (
      <p className="text-destructive text-ui" role="alert">
        {errorMessage(error)}
      </p>
    );
  } else if (data === null) {
    body = (
      <p className="text-muted-foreground text-sm" data-testid="connections-unavailable">
        Managed connections are not available on this server. The server operator must configure a
        credential cipher (the key that encrypts stored credentials) before connections can be
        created.
      </p>
    );
  } else if (editing !== null) {
    body = (
      <ManagedConnectionForm
        key={editing === "new" ? "new" : editing.id}
        connection={editing === "new" ? undefined : editing}
        canShare={canShare}
        onDone={() => setEditing(null)}
      />
    );
  } else if (data && data.length === 0) {
    body = (
      <p className="text-muted-foreground text-sm" data-testid="connections-empty">
        No connections yet. Create one to give projects model access through a gateway.
      </p>
    );
  } else {
    body = (
      <ul className="divide-y divide-border">
        {(data ?? []).map((connection) => (
          <ConnectionRow
            key={connection.id}
            connection={connection}
            canChange={connection.scope === "personal" || canShare}
            onEdit={() => setEditing(connection)}
          />
        ))}
      </ul>
    );
  }

  return (
    <div data-testid="settings-connections">
      <h1 className="text-2xl font-medium">Connections</h1>
      <p className="mt-1 text-sm text-muted-foreground max-md:hidden">
        Model gateway connections that projects can bind. Sessions use the stored key without ever
        seeing it.
      </p>
      <div className="mt-6">
        <SettingsGroup
          title={
            editing === null
              ? "Gateway connections"
              : editing === "new"
                ? "New connection"
                : "Edit connection"
          }
        >
          <div className="flex flex-col gap-4">
            {body}
            {data && editing === null && (
              <div>
                <Button type="button" size="sm" onClick={() => setEditing("new")}>
                  <PlusIcon className="ui-icon" />
                  New connection
                </Button>
              </div>
            )}
          </div>
        </SettingsGroup>
      </div>
    </div>
  );
}
