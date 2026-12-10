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
import { SettingsGroup } from "@/components/SettingsGroup";
import {
  useCanManageShared,
  useConnectionsEnabled,
  useCreateManagedConnection,
  useDeleteManagedConnection,
  useDeletePassthroughKey,
  useManagedConnections,
  usePassthroughKeys,
  useSetPassthroughKey,
  useUpdateManagedConnection,
} from "@/hooks/useConnections";
import {
  CONNECTION_BACKENDS,
  CONNECTION_FAMILIES,
  COPILOT_CONNECTION_NOTE,
  FAMILY_LABELS,
  type ConnectionBackend,
  type ManagedConnection,
  sessionsNotice,
} from "@/lib/connectionsApi";
import {
  ARCHESTRA_ROUTE,
  FAMILY_ACCESS_LABELS,
  type FamilyAccess,
  INFERENCE_KEY_HINT,
  INFERENCE_KEY_LABEL,
  type ManagedConnectionDraft,
  PASSTHROUGH_KEY_HINT,
  PASSTHROUGH_KEY_LABEL,
  type PassthroughKeyRow,
  REPORTING_KEY_LABEL,
  buildCreateBody,
  buildPatchBody,
  draftFromConnection,
  draftInferenceUrl,
  emptyManagedDraft,
  familyAccess,
  familyAccessChoices,
  familyAccessHint,
  familyAccessRows,
  gatewayDraftUnsaved,
  gatewayHostChanged,
  managedDraftProblem,
  passthroughKeyHint,
  passthroughKeyRows,
  reportingKeyHint,
  withBackend,
  withFamilyAccess,
} from "@/lib/connectionsForm";
import { ManagedConnectionModels } from "./ManagedConnectionModels";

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
      {/* flex-1: side-by-side rows with hints of different lengths keep their inputs aligned. */}
      <label htmlFor={htmlFor} className="flex flex-1 flex-col">
        <span className="font-medium text-ui">{label}</span>
        {hint && <span className="text-muted-foreground text-sm">{hint}</span>}
      </label>
      {children}
    </div>
  );
}

/**
 * Write-only key field: a stored key shows as a mask with a "Replace key" action.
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
  const subscription = draft.authMode === "subscription_passthrough";

  const submit = () => {
    if (problem) return;
    const onSuccess = (saved: ManagedConnection) => {
      const notice = sessionsNotice(saved.sessions);
      toast.success(
        [connection ? "Connection saved" : "Connection created", notice].filter(Boolean).join(". "),
      );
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

  const unsaved = connection !== undefined && gatewayDraftUnsaved(connection, draft);
  const harnessPicker = subscription ? (
    <Row label="Harnesses" hint="A Claude subscription connection serves Claude only.">
      <span className="text-ui">{FAMILY_LABELS.claude}</span>
    </Row>
  ) : (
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
  );

  return (
    <form
      className="flex flex-col gap-6"
      data-testid="managed-connection-form"
      onSubmit={(e) => {
        e.preventDefault();
        submit();
      }}
    >
      <SettingsGroup title="Connection" testId="mc-connection">
        <div className="flex flex-col gap-4">
          <Row
            label="Name"
            hint="How this connection is listed when you bind it to a project."
            htmlFor="mc-name"
          >
            <Input id="mc-name" value={draft.name} onChange={(e) => set("name", e.target.value)} />
          </Row>
          <div className="grid gap-4 sm:grid-cols-[12rem_1fr]">
            <Row label="Backend" htmlFor="mc-backend">
              <Select
                value={draft.backend}
                onValueChange={(v) => setDraft((prev) => withBackend(prev, v as ConnectionBackend))}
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
            <Row label="Gateway URL" htmlFor="mc-url">
              <Input
                id="mc-url"
                placeholder="https://gateway.example.com"
                value={draft.gatewayUrl}
                onChange={(e) => set("gatewayUrl", e.target.value)}
              />
            </Row>
          </div>
          <p className="-mt-2 text-muted-foreground text-sm">
            generic fits any gateway that speaks the harness's API; pick litellm or archestra for
            those products.
          </p>
          <div
            className={
              draft.backend === "archestra" ? "grid gap-4 sm:grid-cols-2" : "flex flex-col gap-4"
            }
          >
            <Row
              label="Route"
              hint={
                draft.backend === "archestra"
                  ? `Archestra serves chat at ${ARCHESTRA_ROUTE}; left empty, the server uses it.`
                  : draft.backend === "litellm"
                    ? "Leave empty: LiteLLM serves every API at its root, and a /v1 route breaks Claude Code."
                    : "Optional path added to the URL, such as /v1."
              }
              htmlFor="mc-route"
            >
              <Input
                id="mc-route"
                value={draft.route}
                onChange={(e) => set("route", e.target.value)}
              />
            </Row>
            {draft.backend === "archestra" && (
              <Row
                label="Agent ID (optional)"
                hint={`Routes through one Archestra agent: ${ARCHESTRA_ROUTE}/<agent ID>.`}
                htmlFor="mc-agent"
              >
                <Input
                  id="mc-agent"
                  value={draft.agentId}
                  onChange={(e) => set("agentId", e.target.value)}
                />
              </Row>
            )}
          </div>
          {draft.gatewayUrl.trim() && (
            <p className="text-muted-foreground text-sm" data-testid="mc-inference-url">
              Discover, Test and sessions call <code>{draftInferenceUrl(draft)}</code>
            </p>
          )}
          {familyAccessRows(draft).map((family) => {
            const access = familyAccess(draft, family);
            return (
              <Row
                key={family}
                label={`${FAMILY_LABELS[family]} access`}
                htmlFor={`mc-access-${family}`}
                hint={familyAccessHint(access)}
              >
                <Select
                  value={access}
                  onValueChange={(v) =>
                    setDraft((prev) => withFamilyAccess(prev, family, v as FamilyAccess))
                  }
                >
                  <SelectTrigger id={`mc-access-${family}`} className="w-full">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    {familyAccessChoices(draft, family).map((choice) => (
                      <SelectItem key={choice} value={choice}>
                        {FAMILY_ACCESS_LABELS[choice]}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </Row>
            );
          })}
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
        </div>
      </SettingsGroup>
      <SettingsGroup title="Keys" testId="mc-keys">
        <div className="flex flex-col gap-4">
          <SecretField
            id="mc-api-key"
            label={subscription ? PASSTHROUGH_KEY_LABEL : INFERENCE_KEY_LABEL}
            hint={
              keysReset
                ? "The gateway is on another host: enter the key for that gateway."
                : `${subscription ? PASSTHROUGH_KEY_HINT : INFERENCE_KEY_HINT} Stored encrypted on the server and never shown again.`
            }
            masked={keysReset ? null : (connection?.api_key ?? null)}
            value={draft.apiKey}
            onChange={(v) => set("apiKey", v)}
          />
          <SecretField
            id="mc-budget-key"
            label={`${REPORTING_KEY_LABEL} (optional)`}
            hint={reportingKeyHint(draft.backend)}
            masked={keysReset ? null : (connection?.budget_key ?? null)}
            value={draft.budgetKey}
            onChange={(v) => set("budgetKey", v)}
            onRemove={(removed) => set("clearBudgetKey", removed)}
            removed={draft.clearBudgetKey}
          />
        </div>
      </SettingsGroup>
      <ManagedConnectionModels
        connection={connection}
        backend={draft.backend}
        subscription={subscription}
        harnesses={draft.harnesses}
        harnessPicker={harnessPicker}
        models={draft.models}
        unsaved={unsaved}
        onChange={(models) => set("models", models)}
      />
      {problem && <p className="text-muted-foreground text-sm">{problem}</p>}
      <div className="sticky bottom-0 z-10 flex justify-end gap-2 border-t border-border bg-background py-4">
        <Button type="button" variant="ghost" onClick={onDone} disabled={pending}>
          Cancel
        </Button>
        <Button type="submit" loading={pending} disabled={problem !== null}>
          {connection ? "Save changes" : "Create connection"}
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
        <span className="truncate text-muted-foreground text-sm" data-testid="mc-row-url">
          {connection.backend} · {connection.base_url ?? connection.gateway_url + connection.route}
        </span>
        <span className="text-muted-foreground text-sm">
          {connection.harnesses.map((f) => FAMILY_LABELS[f]).join(", ")} ·{" "}
          {connection.models.length === 0
            ? "no models"
            : `${new Set(connection.models.map((m) => m.id)).size} models`}
          {connection.own_login?.length
            ? ` · own login: ${connection.own_login.map((f) => FAMILY_LABELS[f]).join(", ")}`
            : ""}
        </span>
        <span className="text-muted-foreground text-sm" data-testid="mc-row-keys">
          {INFERENCE_KEY_LABEL} <code>{connection.api_key ?? "none"}</code>
          {connection.budget_key ? (
            <>
              {" "}
              · {REPORTING_KEY_LABEL} <code>{connection.budget_key}</code>
            </>
          ) : null}
        </span>
        {connection.auto_models && connection.auto_models.status !== "ok" && (
          <span className="text-amber-600 text-sm dark:text-amber-400">
            No automatic model for{" "}
            {connection.auto_models.families.map((f) => FAMILY_LABELS[f]).join(", ")}:{" "}
            {connection.auto_models.message}
          </span>
        )}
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
                  onSuccess: (sessions) => {
                    setConfirming(false);
                    toast.success(
                      ["Connection deleted", sessionsNotice(sessions)].filter(Boolean).join(". "),
                    );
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

function PassthroughKeyItem({ row }: { row: PassthroughKeyRow }) {
  const save = useSetPassthroughKey();
  const remove = useDeletePassthroughKey();
  const [value, setValue] = useState("");
  const pending = save.isPending || remove.isPending;
  const onError = (error: unknown) => toast.error(errorMessage(error));
  const missing = row.stored === null && row.connections.length > 0;
  return (
    <li className="flex flex-col gap-2 py-3" data-testid={`passthrough-key-${row.origin}`}>
      <SecretField
        // A saved key shows masked again, with an empty input.
        key={row.stored?.key ?? "none"}
        id={`pk-${row.origin}`}
        label={row.origin}
        masked={row.stored?.key ?? null}
        value={value}
        onChange={setValue}
      />
      <p
        className={
          missing ? "text-amber-600 text-sm dark:text-amber-400" : "text-muted-foreground text-sm"
        }
        data-testid={missing ? "passthrough-key-missing" : undefined}
      >
        {passthroughKeyHint(row)}
      </p>
      <div className="flex gap-2">
        <Button
          type="button"
          size="sm"
          loading={save.isPending}
          disabled={!value || pending}
          onClick={() =>
            save.mutate(
              { gatewayUrl: row.origin, key: value },
              {
                onSuccess: (saved) => {
                  setValue("");
                  toast.success(
                    ["Passthrough key saved", sessionsNotice(saved.sessions)]
                      .filter(Boolean)
                      .join(". "),
                  );
                },
                onError,
              },
            )
          }
        >
          Save key
        </Button>
        {row.stored && (
          <Button
            type="button"
            variant="ghost"
            size="sm"
            loading={remove.isPending}
            disabled={pending}
            onClick={() =>
              remove.mutate(row.stored?.id ?? "", {
                onSuccess: (sessions) =>
                  toast.success(
                    ["Passthrough key removed", sessionsNotice(sessions)]
                      .filter(Boolean)
                      .join(". "),
                  ),
                onError,
              })
            }
          >
            <Trash2Icon /> Remove key
          </Button>
        )}
      </div>
    </li>
  );
}

/** The viewer's own passthrough keys, one per gateway of an own-login connection. */
function PassthroughKeysSection({ connections }: { connections: ManagedConnection[] }) {
  const { data: keys, isError, error } = usePassthroughKeys();
  const rows = passthroughKeyRows(connections, keys ?? []);
  return (
    <SettingsGroup title="Your passthrough keys" testId="passthrough-keys">
      <div className="flex flex-col gap-2">
        <p className="text-muted-foreground text-sm">
          Your personal Archestra passthrough virtual key for each gateway. It only identifies you:
          your Claude or Codex login stays on your host. Stored encrypted, never shown again, and
          used only for your own sessions.
        </p>
        {isError ? (
          <p className="text-destructive text-ui" role="alert">
            {errorMessage(error)}
          </p>
        ) : rows.length === 0 ? (
          <p className="text-muted-foreground text-sm" data-testid="passthrough-keys-empty">
            No connection you can use runs a harness on your own login, so you need no passthrough
            key.
          </p>
        ) : (
          <ul className="divide-y divide-border">
            {rows.map((row) => (
              <PassthroughKeyItem key={row.origin} row={row} />
            ))}
          </ul>
        )}
      </div>
    </SettingsGroup>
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
    return (
      <div data-testid="settings-connections">
        <h1 className="text-2xl font-medium">
          {editing === "new" ? "New connection" : `Edit ${editing.name}`}
        </h1>
        <div className="mt-6">
          <ManagedConnectionForm
            key={editing === "new" ? "new" : editing.id}
            connection={editing === "new" ? undefined : editing}
            canShare={canShare}
            onDone={() => setEditing(null)}
          />
        </div>
      </div>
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
        <SettingsGroup title="Gateway connections">
          <div className="flex flex-col gap-4">
            {body}
            {data && (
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
      {data && (
        <div className="mt-6">
          <PassthroughKeysSection connections={data} />
        </div>
      )}
    </div>
  );
}
