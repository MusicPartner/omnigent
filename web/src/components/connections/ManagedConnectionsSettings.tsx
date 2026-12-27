// Settings > Model connections: the viewer's managed connections (and the shared ones), with create,
// edit and delete. Keys are write-only: a stored key shows masked and is only ever replaced.

import { PencilIcon, PlusIcon, Trash2Icon } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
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
  useManagedConnections,
  useUpdateManagedConnection,
} from "@/hooks/useConnections";
import {
  BACKEND_LABELS,
  CONNECTION_BACKENDS,
  CONNECTION_FAMILIES,
  FAMILY_LABELS,
  type ConnectionBackend,
  type ManagedConnection,
  sessionsNotice,
} from "@/lib/connectionsApi";
import {
  ARCHESTRA_ROUTE,
  INFERENCE_KEY_LABEL,
  type ManagedConnectionDraft,
  PASSTHROUGH_KEY_LABEL,
  REPORTING_KEY_LABEL,
  autoModelWarning,
  buildCreateBody,
  buildPatchBody,
  draftFromConnection,
  draftInferenceUrl,
  emptyManagedDraft,
  gatewayDraftUnsaved,
  gatewayHostChanged,
  inferenceKeyHint,
  inferenceUsers,
  keySummary,
  managedDraftProblem,
  modelCountLabel,
  passthroughKeyHint,
  passthroughOffered,
  passthroughOnly,
  passthroughUsers,
  reportingKeyApplies,
  reportingKeyHint,
  reportingKeyShown,
  UNUSED_KEY_HINT,
  storedKeys,
  withBackend,
  withHarnesses,
  withPassthroughFamilies,
  withShared,
} from "@/lib/connectionsForm";
import { type Host, useHosts } from "@/hooks/useHosts";
import { connectionModeCopy } from "@/lib/forkCopilotAccount";
import { MODEL_CONNECTIONS_ENTRY } from "@/pages/settings/search/catalog/forkSettings";
import { settingsControlProps } from "@/pages/settings/search/settingsControl";
import { SettingsItem } from "@/pages/settings/search/SettingsItem";
import {
  SettingsDataRegion,
  settingsOverlayProps,
  SettingsOwner,
  settingsRowOverlayProps,
} from "@/pages/settings/search/settingsOwnership";
import { HarnessMultiSelect } from "./HarnessMultiSelect";
import { ConnectionWarning, ManagedConnectionModels } from "./ManagedConnectionModels";

function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : "Something went wrong.";
}

/** What each backend is for, shown under the Backend select for the one chosen. */
const BACKEND_HINTS: Record<ConnectionBackend, string> = {
  generic:
    "Generic works with any gateway that speaks the harness's API. Choose LiteLLM or Archestra for those products.",
  litellm: "For a LiteLLM proxy. It serves every API at its root, so leave the route empty.",
  archestra: "For an Archestra gateway. Its route is the model router unless you name an agent.",
};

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
  part,
  label,
  hint,
  masked,
  value,
  onChange,
  onRemove,
  removed = false,
}: {
  id: string;
  part: "passthroughKey" | "apiKey" | "budgetKey";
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
            {...settingsControlProps(MODEL_CONNECTIONS_ENTRY, part)}
            id={id}
            type="password"
            autoComplete="off"
            value={value}
            onChange={(e) => onChange(e.target.value)}
            placeholder={masked === null ? "" : "New key"}
          />
          {masked !== null && (
            <Button
              {...settingsControlProps(MODEL_CONNECTIONS_ENTRY, "cancel")}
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
          <Button
            {...settingsControlProps(MODEL_CONNECTIONS_ENTRY, "replaceKey")}
            type="button"
            variant="outline"
            size="sm"
            onClick={() => setReplacing(true)}
          >
            Replace key
          </Button>
          {onRemove && (
            <Button
              {...settingsControlProps(
                MODEL_CONNECTIONS_ENTRY,
                "removeKey",
                removed ? { alternative: "keep" } : undefined,
              )}
              type="button"
              variant="outline"
              size="sm"
              onClick={() => onRemove(!removed)}
            >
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
  const [saveError, setSaveError] = useState<string | null>(null);
  const set = <K extends keyof ManagedConnectionDraft>(key: K, value: ManagedConnectionDraft[K]) =>
    setDraft((prev) => ({ ...prev, [key]: value }));
  const problem = managedDraftProblem(draft, connection);
  const pending = create.isPending || update.isPending;
  // Another gateway host keeps neither stored key: the user enters its own.
  const stored = storedKeys(connection, draft);
  const keysReset = connection !== undefined && gatewayHostChanged(connection, draft);
  const passthroughFamilies = passthroughUsers(draft);
  const inferenceFamilies = inferenceUsers(draft);

  const submit = () => {
    if (problem) return;
    setSaveError(null);
    const onSuccess = (saved: ManagedConnection) => {
      const notice = sessionsNotice(saved.sessions);
      toast.success(
        [connection ? "Connection saved" : "Connection created", notice].filter(Boolean).join(". "),
      );
      onDone();
    };
    // The server's validation message (such as a missing key) shows next to the form's actions.
    const onError = (error: unknown) => setSaveError(errorMessage(error));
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
  const storedBudgetKey = stored.budgetKey;
  const moved = "The gateway is on another machine: enter the key for that gateway.";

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
            <Input
              {...settingsControlProps(MODEL_CONNECTIONS_ENTRY, "name")}
              id="mc-name"
              value={draft.name}
              onChange={(e) => set("name", e.target.value)}
            />
          </Row>
          <div className="grid gap-4 sm:grid-cols-[12rem_1fr]">
            <Row label="Backend" htmlFor="mc-backend">
              <Select
                value={draft.backend}
                onValueChange={(v) => setDraft((prev) => withBackend(prev, v as ConnectionBackend))}
              >
                <SelectTrigger
                  {...settingsControlProps(MODEL_CONNECTIONS_ENTRY, "backend")}
                  id="mc-backend"
                  className="w-full"
                >
                  <SelectValue />
                </SelectTrigger>
                <SelectContent {...settingsOverlayProps(MODEL_CONNECTIONS_ENTRY, "backend")}>
                  {CONNECTION_BACKENDS.map((backend) => (
                    <SelectItem key={backend} value={backend}>
                      {BACKEND_LABELS[backend]}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </Row>
            <Row label="Gateway URL" htmlFor="mc-url">
              <Input
                {...settingsControlProps(MODEL_CONNECTIONS_ENTRY, "url")}
                id="mc-url"
                placeholder="https://gateway.example.com"
                value={draft.gatewayUrl}
                onChange={(e) => set("gatewayUrl", e.target.value)}
              />
            </Row>
          </div>
          <p className="-mt-2 text-muted-foreground text-sm" data-testid="mc-backend-hint">
            {BACKEND_HINTS[draft.backend]}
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
                {...settingsControlProps(MODEL_CONNECTIONS_ENTRY, "route")}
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
                  {...settingsControlProps(MODEL_CONNECTIONS_ENTRY, "agent")}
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
          <Row
            label="Harnesses"
            hint="Which harnesses a project may use this connection with. Copilot covers GitHub Copilot, in a terminal and without one, and Copilot ACP."
            htmlFor="mc-harnesses"
          >
            <SettingsOwner entry={MODEL_CONNECTIONS_ENTRY} part="harnesses">
              <HarnessMultiSelect
                id="mc-harnesses"
                options={CONNECTION_FAMILIES}
                value={draft.harnesses}
                onChange={(harnesses) => setDraft((prev) => withHarnesses(prev, harnesses))}
                emptyLabel="Pick at least one"
              />
            </SettingsOwner>
          </Row>
          {inferenceFamilies.map((family) => (
            <Row
              key={family}
              label={`Limit ${FAMILY_LABELS[family]} to selected models`}
              hint="When off, offer all compatible gateway models. Saved entries only override matching models."
              htmlFor={`mc-allowlist-${family}`}
            >
              <Switch
                id={`mc-allowlist-${family}`}
                {...settingsControlProps(MODEL_CONNECTIONS_ENTRY, "limit", {
                  runtime: FAMILY_LABELS[family],
                })}
                checked={draft.modelAllowlists?.includes(family) ?? false}
                onCheckedChange={(checked) => {
                  const selected = draft.modelAllowlists ?? [];
                  set(
                    "modelAllowlists",
                    checked ? [...selected, family] : selected.filter((f) => f !== family),
                  );
                }}
              />
            </Row>
          ))}
          {canShare && !connection && (
            <label className="flex items-center justify-between gap-4">
              <span className="flex flex-col">
                <span className="font-medium text-ui">Shared with everyone</span>
                <span className="text-muted-foreground text-sm">
                  Every user's projects can bind a shared connection. Only admins can create one.
                </span>
              </span>
              <Switch
                {...settingsControlProps(MODEL_CONNECTIONS_ENTRY, "shared")}
                checked={draft.shared}
                onCheckedChange={(checked) => setDraft((prev) => withShared(prev, checked))}
              />
            </label>
          )}
        </div>
      </SettingsGroup>
      <SettingsGroup title="Keys" testId="mc-keys">
        <div className="flex flex-col gap-4">
          {passthroughOffered(draft) && (
            <Row
              label="Use a passthrough key for"
              hint="These harnesses keep the user's own sign-in; the gateway only receives the passthrough key."
              htmlFor="mc-passthrough-families"
            >
              <SettingsOwner entry={MODEL_CONNECTIONS_ENTRY} part="passthroughFor">
                <HarnessMultiSelect
                  id="mc-passthrough-families"
                  options={draft.harnesses}
                  value={passthroughFamilies}
                  onChange={(families) =>
                    setDraft((prev) => withPassthroughFamilies(prev, families))
                  }
                  emptyLabel="None"
                />
              </SettingsOwner>
            </Row>
          )}
          {passthroughFamilies.length > 0 && (
            <SecretField
              id="mc-passthrough-key"
              part="passthroughKey"
              label={PASSTHROUGH_KEY_LABEL}
              hint={keysReset ? moved : passthroughKeyHint(passthroughFamilies)}
              masked={stored.passthroughKey}
              value={draft.passthroughKey}
              onChange={(v) => set("passthroughKey", v)}
            />
          )}
          {/* A stored key stays visible while unused, so it can be removed. */}
          {(inferenceFamilies.length > 0 || stored.apiKey) && (
            <SecretField
              id="mc-api-key"
              part="apiKey"
              label={INFERENCE_KEY_LABEL}
              hint={keysReset ? moved : inferenceKeyHint(inferenceFamilies)}
              masked={stored.apiKey}
              value={draft.apiKey}
              onChange={(v) => set("apiKey", v)}
              onRemove={
                inferenceFamilies.length > 0 ? undefined : (removed) => set("clearApiKey", removed)
              }
              removed={inferenceFamilies.length === 0 && draft.clearApiKey}
            />
          )}
          {reportingKeyShown(draft, storedBudgetKey) && (
            <details className="flex flex-col" data-testid="mc-reporting">
              <summary
                {...settingsControlProps(MODEL_CONNECTIONS_ENTRY, "reporting", {
                  runtime: storedBudgetKey ?? "",
                })}
                className="cursor-pointer font-medium text-ui"
              >
                Usage reporting (optional)
                {storedBudgetKey && (
                  <span className="ml-2 font-normal text-muted-foreground text-sm">
                    {REPORTING_KEY_LABEL} <code>{storedBudgetKey}</code>
                  </span>
                )}
              </summary>
              <div className="mt-3">
                <SecretField
                  id="mc-budget-key"
                  part="budgetKey"
                  label={REPORTING_KEY_LABEL}
                  hint={
                    reportingKeyApplies(draft) ? reportingKeyHint(draft.backend) : UNUSED_KEY_HINT
                  }
                  masked={storedBudgetKey}
                  value={draft.budgetKey}
                  onChange={(v) => set("budgetKey", v)}
                  onRemove={(removed) => set("clearBudgetKey", removed)}
                  removed={draft.clearBudgetKey}
                />
              </div>
            </details>
          )}
        </div>
      </SettingsGroup>
      <ManagedConnectionModels
        connection={connection}
        backend={draft.backend}
        harnesses={draft.harnesses}
        passthroughFamilies={passthroughFamilies}
        models={draft.models}
        unsaved={unsaved}
        onChange={(models) => set("models", models)}
      />
      {problem && <p className="text-muted-foreground text-sm">{problem}</p>}
      {saveError && (
        <p className="text-destructive text-ui" role="alert" data-testid="mc-save-error">
          {saveError}
        </p>
      )}
      {/* The form's last element, in the page flow: nothing renders below the actions. */}
      <div className="flex justify-end gap-2 border-border border-t pt-4" data-testid="mc-actions">
        <Button
          {...settingsControlProps(MODEL_CONNECTIONS_ENTRY, "cancel")}
          type="button"
          variant="ghost"
          onClick={onDone}
          disabled={pending}
        >
          Cancel
        </Button>
        <Button
          {...settingsControlProps(
            MODEL_CONNECTIONS_ENTRY,
            "save",
            connection ? undefined : { alternative: "create" },
          )}
          type="submit"
          loading={pending}
          disabled={problem !== null}
        >
          {connection ? "Save changes" : "Create connection"}
        </Button>
      </div>
    </form>
  );
}

function ConnectionRow({
  connection,
  hosts,
  canChange,
  onEdit,
}: {
  connection: ManagedConnection;
  hosts: readonly Host[] | undefined;
  canChange: boolean;
  onEdit: () => void;
}) {
  const remove = useDeleteManagedConnection();
  const [confirming, setConfirming] = useState(false);
  const autoWarning = autoModelWarning(connection, "list");
  // The keys are masked on the edit form, which labels each one; the list shows what they do.
  return (
    <li
      id={`connection-${connection.id}`}
      className="flex items-start gap-4 py-3"
      data-testid={`managed-connection-${connection.id}`}
    >
      <div className="flex min-w-0 flex-1 basis-0 flex-col">
        <span className="flex flex-wrap items-center gap-2 font-medium text-ui">
          {connection.name}
          <Badge variant={connection.scope === "shared" ? "secondary" : "outline"}>
            {connection.scope === "shared" ? "Shared" : "Personal"}
          </Badge>
        </span>
        <span className="truncate text-muted-foreground text-sm" data-testid="mc-row-url">
          {BACKEND_LABELS[connection.backend]} ·{" "}
          {connection.base_url ?? connection.gateway_url + connection.route}
        </span>
        <span className="text-muted-foreground text-sm" data-testid="mc-row-access">
          {keySummary(connection)}
        </span>
        <span className="text-muted-foreground text-sm" data-testid="mc-row-models">
          {passthroughOnly(connection) && connection.models.length === 0
            ? "Uses your own sign-in"
            : modelCountLabel(connection.models)}
        </span>
        {autoWarning && <ConnectionWarning>{autoWarning}</ConnectionWarning>}
        {connection.passthrough_families.includes("copilot") &&
          hosts?.map((host) => {
            if (host.status !== "online") return null;
            const warning = connectionModeCopy(host.harness_accounts?.copilot, host.name);
            return warning && <ConnectionWarning key={host.host_id}>{warning}</ConnectionWarning>;
          })}
      </div>
      {canChange && (
        <div className="flex shrink-0 gap-1">
          <Button
            data-settings-row-action="edit"
            type="button"
            variant="ghost"
            size="xs"
            onClick={onEdit}
          >
            <PencilIcon /> Edit
          </Button>
          <Button
            data-settings-row-action="delete"
            type="button"
            variant="ghost"
            size="xs"
            onClick={() => setConfirming(true)}
          >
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
        <DialogContent
          {...settingsRowOverlayProps(MODEL_CONNECTIONS_ENTRY, "connections", "delete")}
        >
          <DialogHeader>
            <DialogTitle>Delete {connection.name}?</DialogTitle>
            <DialogDescription>
              Projects bound to this connection lose their model access. This cannot be undone.
            </DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button
              data-settings-row-action="cancel"
              type="button"
              variant="ghost"
              onClick={() => setConfirming(false)}
              disabled={remove.isPending}
            >
              Cancel
            </Button>
            <Button
              data-settings-row-action="confirm"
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

/** The Model connections settings page. Renders nothing while the release flag is off. */
export function ManagedConnectionsSettings() {
  const enabled = useConnectionsEnabled();
  const canShare = useCanManageShared();
  const { data, isLoading, isError, error } = useManagedConnections(enabled);
  const [editing, setEditing] = useState<ManagedConnection | "new" | null>(null);
  const { data: hosts } = useHosts({
    enabled:
      enabled &&
      editing === null &&
      !!data?.some((row) => row.passthrough_families.includes("copilot")),
  });
  if (!enabled) return null;

  let body: React.ReactNode;
  if (isLoading) {
    body = (
      <p className="text-muted-foreground text-sm" data-testid="connections-loading">
        Loading connections…
      </p>
    );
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
        credential cipher, which encrypts stored credentials, before connections can be created: set{" "}
        <code>OMNIGENT_CREDENTIAL_CIPHER</code> and the key it needs.
      </p>
    );
  } else if (editing !== null) {
    return (
      <SettingsItem entry={MODEL_CONNECTIONS_ENTRY} data-testid="settings-connections">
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
      </SettingsItem>
    );
  } else if (data && data.length === 0) {
    body = (
      <p className="text-muted-foreground text-sm" data-testid="connections-empty">
        No connections yet. Create one to give projects model access through a gateway.
      </p>
    );
  } else {
    body = (
      <SettingsDataRegion entry={MODEL_CONNECTIONS_ENTRY} region="connections">
        <ul className="divide-y divide-border">
          {(data ?? []).map((connection) => (
            <ConnectionRow
              key={connection.id}
              connection={connection}
              hosts={hosts}
              canChange={connection.scope === "personal" || canShare}
              onEdit={() => setEditing(connection)}
            />
          ))}
        </ul>
      </SettingsDataRegion>
    );
  }
  const ready = Boolean(data);

  return (
    <SettingsItem entry={MODEL_CONNECTIONS_ENTRY} data-testid="settings-connections">
      <h1 className="text-2xl font-medium">{MODEL_CONNECTIONS_ENTRY.label}</h1>
      <p className="mt-1 text-sm text-muted-foreground max-md:hidden">
        {MODEL_CONNECTIONS_ENTRY.description}
      </p>
      <div className="mt-6">
        <SettingsGroup title="Gateway connections">
          <div className="flex flex-col gap-4">
            {body}
            {ready && (
              <div>
                <Button
                  {...settingsControlProps(MODEL_CONNECTIONS_ENTRY, "new")}
                  type="button"
                  size="sm"
                  onClick={() => setEditing("new")}
                >
                  <PlusIcon className="ui-icon" />
                  New connection
                </Button>
              </div>
            )}
          </div>
        </SettingsGroup>
      </div>
    </SettingsItem>
  );
}
