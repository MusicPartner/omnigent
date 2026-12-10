// Settings › Connections: the viewer's managed connections (and the shared ones), with
// create, edit and delete, and the viewer's own keys per gateway and harness. Keys are
// write-only: a stored key shows masked and is only ever replaced, never read back.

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
  useConnectionCapabilities,
  useConnectionsEnabled,
  useCreateManagedConnection,
  useDeleteManagedConnection,
  useDeletePersonKey,
  useManagedConnections,
  usePersonKeys,
  useSetPersonKey,
  useUpdateManagedConnection,
} from "@/hooks/useConnections";
import {
  type AccessMode,
  CONNECTION_BACKENDS,
  type ConnectionBackend,
  type ConnectionCapabilities,
  type ConnectionFamily,
  type KeyKind,
  type ManagedConnection,
  type PersonKey,
  sessionsNotice,
} from "@/lib/connectionsApi";
import {
  ACCESS_MODE_LABELS,
  ARCHESTRA_ROUTE,
  INFERENCE_KEY_LABEL,
  KEY_KIND_LABELS,
  type ManagedConnectionDraft,
  PASSTHROUGH_KEY_HINT,
  PASSTHROUGH_KEY_LABEL,
  type PersonKeyRow,
  REPORTING_KEY_LABEL,
  accessHint,
  accessSummary,
  allowedAccessModes,
  buildCreateBody,
  buildPatchBody,
  connectionKeyFamilies,
  draftAccess,
  draftFromConnection,
  autoModelFamilies,
  draftInferenceUrl,
  emptyManagedDraft,
  familyLabel,
  familyModelSources,
  gatewayDraftUnsaved,
  gatewayHostChanged,
  inferenceKeyHint,
  keyGatewayChoices,
  keyKindsFor,
  managedDraftProblem,
  needsConnectionKey,
  personKeyGroups,
  personKeyHint,
  personKeyMissing,
  reportingKeyApplies,
  reportingKeyHint,
  withBackend,
  withFamilyAccess,
  withHarness,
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
    <div className="flex min-w-0 flex-col gap-1.5">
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
        <div className="flex flex-wrap items-center gap-2">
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

/**
 * The one place a connection's access is chosen: per harness the server lists, whether the
 * connection serves it and, among the modes the server allows, how it gets model access.
 */
function AccessBlock({
  draft,
  capabilities,
  onHarness,
  onAccess,
}: {
  draft: ManagedConnectionDraft;
  capabilities: ConnectionCapabilities;
  onHarness: (family: ConnectionFamily, on: boolean) => void;
  onAccess: (family: ConnectionFamily, mode: AccessMode) => void;
}) {
  return (
    <SettingsGroup title="Access" testId="mc-access">
      <div className="flex flex-col gap-3">
        <p className="text-muted-foreground text-sm">
          Which harnesses a project may use this connection with, and how each gets model access.
        </p>
        <ul className="flex flex-col divide-y divide-border">
          {capabilities.families.map(({ id, label }) => {
            const served = draft.harnesses.includes(id);
            const mode = draftAccess(draft, id);
            const stored = draft.storedPassthroughKey && id === "claude";
            return (
              <li
                key={id}
                className="flex flex-col gap-1.5 py-3 first:pt-0 last:pb-0"
                data-testid={`mc-access-${id}`}
              >
                <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-2">
                  <label className="flex items-center gap-2 font-medium text-ui">
                    <Checkbox
                      aria-label={label}
                      checked={served}
                      onCheckedChange={(checked) => onHarness(id, checked === true)}
                    />
                    {label}
                  </label>
                  {served && (
                    <Select value={mode} onValueChange={(v) => onAccess(id, v as AccessMode)}>
                      <SelectTrigger
                        id={`mc-access-mode-${id}`}
                        aria-label={`${label} access`}
                        className="w-full sm:w-64"
                      >
                        <SelectValue />
                      </SelectTrigger>
                      <SelectContent>
                        {allowedAccessModes(capabilities, draft.backend, id).map((choice) => (
                          <SelectItem key={choice} value={choice}>
                            {ACCESS_MODE_LABELS[choice]}
                          </SelectItem>
                        ))}
                      </SelectContent>
                    </Select>
                  )}
                </div>
                <p className="text-muted-foreground text-sm" data-testid={`mc-access-hint-${id}`}>
                  {!served
                    ? "Not served by this connection."
                    : stored
                      ? `${label} keeps your own login, and this connection stores your own ` +
                        "passthrough key (the form from before per-person keys). Choose an " +
                        "access mode to change that."
                      : accessHint(mode, label, id)}
                </p>
              </li>
            );
          })}
        </ul>
      </div>
    </SettingsGroup>
  );
}

function ManagedConnectionForm({
  connection,
  capabilities,
  canShare,
  onDone,
}: {
  /** The connection being edited; absent when creating. */
  connection?: ManagedConnection;
  capabilities: ConnectionCapabilities;
  canShare: boolean;
  onDone: () => void;
}) {
  const create = useCreateManagedConnection();
  const update = useUpdateManagedConnection();
  const { data: personKeys } = usePersonKeys();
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
  const keyUsers = connectionKeyFamilies(draft).map((f) => familyLabel(capabilities, f));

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
        { id: connection.id, body: buildPatchBody(draft, capabilities, connection) },
        { onSuccess, onError },
      );
    } else {
      create.mutate(buildCreateBody(draft, capabilities), { onSuccess, onError });
    }
  };

  const unsaved = connection !== undefined && gatewayDraftUnsaved(connection, draft);
  const storedBudgetKey = keysReset ? null : (connection?.budget_key ?? null);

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
                onValueChange={(v) =>
                  setDraft((prev) => withBackend(prev, v as ConnectionBackend, capabilities))
                }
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
            <p className="break-all text-muted-foreground text-sm" data-testid="mc-inference-url">
              Discover, Test and sessions call <code>{draftInferenceUrl(draft)}</code>
            </p>
          )}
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
      <AccessBlock
        draft={draft}
        capabilities={capabilities}
        onHarness={(family, on) => setDraft((prev) => withHarness(prev, family, on))}
        onAccess={(family, access) => setDraft((prev) => withFamilyAccess(prev, family, access))}
      />
      <SettingsGroup title="Keys" testId="mc-keys">
        {needsConnectionKey(draft) ? (
          <SecretField
            id="mc-api-key"
            label={draft.storedPassthroughKey ? PASSTHROUGH_KEY_LABEL : INFERENCE_KEY_LABEL}
            hint={
              keysReset
                ? "The gateway is on another host: enter the key for that gateway."
                : `${draft.storedPassthroughKey ? PASSTHROUGH_KEY_HINT : inferenceKeyHint(keyUsers)} Stored encrypted on the server and never shown again.`
            }
            masked={keysReset ? null : (connection?.api_key ?? null)}
            value={draft.apiKey}
            onChange={(v) => set("apiKey", v)}
          />
        ) : (
          <p className="text-muted-foreground text-sm" data-testid="mc-no-connection-key">
            No harness uses the connection key, so this connection stores no Inference API key. Each
            person adds their own keys under Your keys.
          </p>
        )}
      </SettingsGroup>
      <ManagedConnectionModels
        connection={connection}
        backend={draft.backend}
        labels={capabilities}
        harnesses={draft.harnesses}
        sources={familyModelSources(draft, capabilities, personKeys ?? [], connection)}
        models={draft.models}
        unsaved={unsaved}
        onChange={(models) => set("models", models)}
      />
      {reportingKeyApplies(draft) && (
        <details className="flex flex-col" data-testid="mc-reporting">
          <summary className="cursor-pointer font-medium text-ui">
            Usage reporting (optional)
            {storedBudgetKey && (
              <span className="ml-2 font-normal text-muted-foreground text-sm">
                {REPORTING_KEY_LABEL} <code>{storedBudgetKey}</code>
              </span>
            )}
          </summary>
          <div className="mt-3 rounded-xl border border-border bg-card p-4">
            <SecretField
              id="mc-budget-key"
              label={REPORTING_KEY_LABEL}
              hint={reportingKeyHint(draft.backend)}
              masked={storedBudgetKey}
              value={draft.budgetKey}
              onChange={(v) => set("budgetKey", v)}
              onRemove={(removed) => set("clearBudgetKey", removed)}
              removed={draft.clearBudgetKey}
            />
          </div>
        </details>
      )}
      {problem && <p className="text-muted-foreground text-sm">{problem}</p>}
      {/* The form's last element, in the page flow: nothing renders below the actions. */}
      <div className="flex justify-end gap-2 border-border border-t pt-4" data-testid="mc-actions">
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
  capabilities,
  canChange,
  onEdit,
}: {
  connection: ManagedConnection;
  capabilities: ConnectionCapabilities;
  canChange: boolean;
  onEdit: () => void;
}) {
  const remove = useDeleteManagedConnection();
  const [confirming, setConfirming] = useState(false);
  const keyLabel =
    connection.api_key_kind === "passthrough" ? PASSTHROUGH_KEY_LABEL : INFERENCE_KEY_LABEL;
  return (
    <li
      className="flex flex-wrap items-start justify-between gap-x-4 gap-y-2 py-3"
      data-testid={`managed-connection-${connection.id}`}
    >
      <div className="flex min-w-0 flex-col">
        <span className="flex flex-wrap items-center gap-2 font-medium text-ui">
          {connection.name}
          <Badge variant={connection.scope === "shared" ? "secondary" : "outline"}>
            {connection.scope === "shared" ? "Shared" : "Personal"}
          </Badge>
        </span>
        <span className="truncate text-muted-foreground text-sm" data-testid="mc-row-url">
          {connection.backend} · {connection.base_url ?? connection.gateway_url + connection.route}
        </span>
        <span className="text-muted-foreground text-sm" data-testid="mc-row-access">
          {accessSummary(connection, capabilities)}
        </span>
        <span className="text-muted-foreground text-sm" data-testid="mc-row-keys">
          {connection.models.length === 0
            ? "no models"
            : `${new Set(connection.models.map((m) => m.id)).size} models`}{" "}
          ·{" "}
          {connection.api_key ? (
            <>
              {keyLabel} <code>{connection.api_key}</code>
            </>
          ) : (
            "no connection key"
          )}
          {connection.budget_key ? (
            <>
              {" "}
              · {REPORTING_KEY_LABEL} <code>{connection.budget_key}</code>
            </>
          ) : null}
        </span>
        {connection.auto_models &&
          connection.auto_models.status !== "ok" &&
          autoModelFamilies(connection).length > 0 && (
            <span className="text-amber-600 text-sm dark:text-amber-400">
              No automatic model for{" "}
              {autoModelFamilies(connection)
                .map((f) => familyLabel(capabilities, f))
                .join(", ")}
              : {connection.auto_models.message}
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

function keyToast(what: string, sessions: PersonKey["sessions"]): void {
  toast.success([what, sessionsNotice(sessions)].filter(Boolean).join(". "));
}

/** One of the viewer's keys for one harness at one gateway: add, replace or remove. */
function PersonKeyItem({ row, label }: { row: PersonKeyRow; label: string }) {
  const save = useSetPersonKey();
  const remove = useDeletePersonKey();
  const [value, setValue] = useState("");
  const pending = save.isPending || remove.isPending;
  const onError = (error: unknown) => toast.error(errorMessage(error));
  const missing = personKeyMissing(row);
  const name = `${label} ${KEY_KIND_LABELS[row.kind].toLowerCase()}`;
  return (
    <li
      className="flex flex-col gap-2 py-3"
      data-testid={`person-key-${row.origin}-${row.family}-${row.kind}`}
    >
      <SecretField
        // A saved key shows masked again, with an empty input.
        key={row.stored?.key ?? "none"}
        id={`pk-${row.origin}-${row.family}-${row.kind}`}
        label={name}
        masked={row.stored?.key ?? null}
        value={value}
        onChange={setValue}
      />
      <p
        className={
          missing ? "text-amber-600 text-sm dark:text-amber-400" : "text-muted-foreground text-sm"
        }
        data-testid={missing ? "person-key-missing" : undefined}
      >
        {personKeyHint(row, label)}
      </p>
      <div className="flex flex-wrap gap-2">
        <Button
          type="button"
          size="sm"
          loading={save.isPending}
          disabled={!value || pending}
          aria-label={`Save ${name}`}
          onClick={() =>
            save.mutate(
              { gatewayUrl: row.origin, kind: row.kind, family: row.family, key: value },
              {
                onSuccess: (saved) => {
                  setValue("");
                  keyToast(`${name} saved`, saved.sessions);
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
            aria-label={`Remove ${name}`}
            onClick={() =>
              remove.mutate(row.stored?.id ?? "", {
                onSuccess: (sessions) => keyToast(`${name} removed`, sessions),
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

/** A passthrough key stored for every harness at a gateway, from before per-harness keys. */
function GatewayWideKey({ stored }: { stored: PersonKey }) {
  const remove = useDeletePersonKey();
  return (
    <div
      className="flex flex-wrap items-center gap-2 py-2 text-sm"
      data-testid={`person-key-wide-${stored.gateway_origin}`}
    >
      <span className="text-muted-foreground">
        Passthrough key for every harness <code>{stored.key}</code>, stored before per-harness keys.
        A harness on own login uses it until you add one for that harness.
      </span>
      <Button
        type="button"
        variant="ghost"
        size="sm"
        loading={remove.isPending}
        onClick={() =>
          remove.mutate(stored.id, {
            onSuccess: (sessions) => keyToast("Passthrough key removed", sessions),
            onError: (error) => toast.error(errorMessage(error)),
          })
        }
      >
        <Trash2Icon /> Remove key
      </Button>
    </div>
  );
}

const OTHER_GATEWAY = "other";

/** Add a key ahead of time: pick a gateway of a connection you can see, or type its URL. */
function AddKeyForm({
  connections,
  capabilities,
}: {
  connections: ManagedConnection[];
  capabilities: ConnectionCapabilities;
}) {
  const save = useSetPersonKey();
  const gateways = keyGatewayChoices(connections, capabilities);
  const [gateway, setGateway] = useState<string>(gateways[0]?.origin ?? OTHER_GATEWAY);
  const [url, setUrl] = useState("");
  const [family, setFamily] = useState<ConnectionFamily | "">("");
  const [kind, setKind] = useState<KeyKind | "">("");
  const [key, setKey] = useState("");
  const known = gateways.find((entry) => entry.origin === gateway);
  const gatewayUrl = known ? known.origin : url.trim();
  // Only the harnesses and key kinds the gateway's backend takes.
  const families = capabilities.families.filter(
    (entry) => keyKindsFor(capabilities, entry.id, known?.backend).length > 0,
  );
  const kinds = family ? keyKindsFor(capabilities, family, known?.backend) : [];
  const chosenKind = kind && kinds.includes(kind) ? kind : kinds.length === 1 ? kinds[0] : "";
  const ready = /^https?:\/\//i.test(gatewayUrl) && family !== "" && chosenKind !== "" && key;
  return (
    <div className="flex flex-col gap-3 border-border border-t pt-4" data-testid="your-keys-add">
      <span className="font-medium text-ui">Add a key</span>
      <div className="grid gap-3 sm:grid-cols-2">
        <Row label="Gateway" htmlFor="yk-gateway">
          <Select value={gateway} onValueChange={setGateway}>
            <SelectTrigger id="yk-gateway" aria-label="Gateway" className="w-full">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {gateways.map((entry) => (
                <SelectItem key={entry.origin} value={entry.origin}>
                  {entry.origin} ({entry.names.join(", ")})
                </SelectItem>
              ))}
              <SelectItem value={OTHER_GATEWAY}>Another gateway URL</SelectItem>
            </SelectContent>
          </Select>
        </Row>
        {!known && (
          <Row label="Gateway URL" htmlFor="yk-url">
            <Input
              id="yk-url"
              placeholder="https://gateway.example.com"
              value={url}
              onChange={(e) => setUrl(e.target.value)}
            />
          </Row>
        )}
        <Row label="Harness" htmlFor="yk-family">
          <Select value={family} onValueChange={(v) => setFamily(v as ConnectionFamily)}>
            <SelectTrigger id="yk-family" aria-label="Harness" className="w-full">
              <SelectValue placeholder="Choose a harness" />
            </SelectTrigger>
            <SelectContent>
              {families.map((entry) => (
                <SelectItem key={entry.id} value={entry.id}>
                  {entry.label}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </Row>
        <Row label="Key kind" htmlFor="yk-kind">
          <Select
            value={chosenKind}
            onValueChange={(v) => setKind(v as KeyKind)}
            disabled={kinds.length === 0}
          >
            <SelectTrigger id="yk-kind" aria-label="Key kind" className="w-full">
              <SelectValue placeholder="Choose a harness first" />
            </SelectTrigger>
            <SelectContent>
              {kinds.map((entry) => (
                <SelectItem key={entry} value={entry}>
                  {KEY_KIND_LABELS[entry]}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </Row>
        <Row label="Key" htmlFor="yk-key">
          <Input
            id="yk-key"
            type="password"
            autoComplete="off"
            value={key}
            onChange={(e) => setKey(e.target.value)}
          />
        </Row>
      </div>
      <div>
        <Button
          type="button"
          size="sm"
          loading={save.isPending}
          disabled={!ready || save.isPending}
          onClick={() => {
            if (family === "" || chosenKind === "") return;
            save.mutate(
              { gatewayUrl, kind: chosenKind, family, key },
              {
                onSuccess: (saved) => {
                  setKey("");
                  keyToast("Key saved", saved.sessions);
                },
                onError: (error) => toast.error(errorMessage(error)),
              },
            );
          }}
        >
          <PlusIcon className="ui-icon" />
          Add key
        </Button>
      </div>
    </div>
  );
}

/** The viewer's own keys per gateway and harness: the ones connections need, then any other. */
function YourKeysSection({
  connections,
  capabilities,
}: {
  connections: ManagedConnection[];
  capabilities: ConnectionCapabilities;
}) {
  const { data: keys, isLoading, isError, error } = usePersonKeys();
  const groups = personKeyGroups(connections, keys ?? [], capabilities);
  return (
    <SettingsGroup title="Your keys" testId="your-keys">
      <div className="flex flex-col gap-4">
        <p className="text-muted-foreground text-sm">
          Your own keys, per gateway and harness. A passthrough key only identifies you while the
          harness keeps your own login on your host. A personal chat key is your own Inference API
          key, so the gateway uses the subscriptions mapped to it. Stored encrypted, never shown
          again, and used only for your own sessions.
        </p>
        {isLoading ? (
          <p className="text-muted-foreground text-sm" data-testid="your-keys-loading">
            Loading your keys…
          </p>
        ) : isError ? (
          <p className="text-destructive text-ui" role="alert">
            {errorMessage(error)}
          </p>
        ) : (
          <>
            {groups.length === 0 && (
              <p className="text-muted-foreground text-sm" data-testid="your-keys-empty">
                You have no keys, and no connection you can use needs one now. You can add one ahead
                of time.
              </p>
            )}
            {groups.map((group) => (
              <div key={group.origin} data-testid={`your-keys-${group.origin}`}>
                <h3 className="break-all font-medium text-ui">{group.origin}</h3>
                {group.wide && <GatewayWideKey stored={group.wide} />}
                <ul className="divide-y divide-border">
                  {group.rows.map((row) => (
                    <PersonKeyItem
                      key={`${row.family}-${row.kind}`}
                      row={row}
                      label={familyLabel(capabilities, row.family)}
                    />
                  ))}
                </ul>
              </div>
            ))}
            <AddKeyForm connections={connections} capabilities={capabilities} />
          </>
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
  const capabilities = useConnectionCapabilities(enabled);
  const [editing, setEditing] = useState<ManagedConnection | "new" | null>(null);
  if (!enabled) return null;

  let body: React.ReactNode;
  if (isLoading || capabilities.isLoading) {
    body = (
      <p className="text-muted-foreground text-sm" data-testid="connections-loading">
        Loading connections…
      </p>
    );
  } else if (isError || capabilities.isError) {
    body = (
      <p className="text-destructive text-ui" role="alert">
        {errorMessage(isError ? error : capabilities.error)}
      </p>
    );
  } else if (data === null || !capabilities.data) {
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
            capabilities={capabilities.data}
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
    const known = capabilities.data;
    body = (
      <ul className="divide-y divide-border">
        {(data ?? []).map((connection) => (
          <ConnectionRow
            key={connection.id}
            connection={connection}
            capabilities={known}
            canChange={connection.scope === "personal" || canShare}
            onEdit={() => setEditing(connection)}
          />
        ))}
      </ul>
    );
  }
  const ready = Boolean(data && capabilities.data);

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
            {ready && (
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
      {data && capabilities.data && (
        <div className="mt-6">
          <YourKeysSection connections={data} capabilities={capabilities.data} />
        </div>
      )}
    </div>
  );
}
