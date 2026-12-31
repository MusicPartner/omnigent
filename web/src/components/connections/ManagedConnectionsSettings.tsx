// Settings > Model connections: the viewer's managed connections (and the shared ones), with create,
// edit and delete. Keys are write-only: a stored key shows masked and is only ever replaced.

import { PencilIcon, PlusIcon, Trash2Icon } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { PageScroll } from "@/components/PageScroll";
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
import { ForkLoadFailed } from "@/components/ForkLoadFailed";
import { SettingsGroup } from "@/components/SettingsGroup";
import {
  useCanManageShared,
  useCreateManagedConnection,
  useDeleteManagedConnection,
  useHasGatewayList,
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
  reportingKeyHint,
  reportingKeyShown,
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
import {
  ConnectionWarning,
  listedModelsKey,
  ManagedConnectionModels,
} from "./ManagedConnectionModels";
import { writeJson } from "@/projectHome/factoryBoardLanes";
import { ToggleRow } from "./ToggleRow";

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
  part,
  label,
  hint,
  masked,
  value,
  onChange,
  onRemove,
  removed = false,
  replaceable = true,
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
  /** `false` for a stored key that nothing uses: it can only be removed. */
  replaceable?: boolean;
}) {
  const [replacing, setReplacing] = useState(false);
  const showInput = masked === null || (replacing && replaceable);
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
          {replaceable && (
            <Button
              {...settingsControlProps(MODEL_CONNECTIONS_ENTRY, "replaceKey")}
              type="button"
              variant="outline"
              size="sm"
              onClick={() => setReplacing(true)}
            >
              Replace key
            </Button>
          )}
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
  const [initial] = useState(draft);
  const nameRef = useRef<HTMLInputElement>(null);
  useEffect(() => nameRef.current?.focus(), []);
  const cancel = () => {
    const typed = JSON.stringify(draft) !== JSON.stringify(initial);
    if (!typed || window.confirm("Discard your changes to this connection?")) onDone();
  };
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
  const moved = "The gateway has a new address: enter the key for it.";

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
            hint="The name you see when you choose a connection for a project."
            htmlFor="mc-name"
          >
            <Input
              {...settingsControlProps(MODEL_CONNECTIONS_ENTRY, "name")}
              id="mc-name"
              ref={nameRef}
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
          {draft.backend === "generic" && (
            <p className="-mt-2 text-muted-foreground text-sm" data-testid="mc-backend-hint">
              For a LiteLLM or Archestra gateway, choose that backend.
            </p>
          )}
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
              Requests go to <code>{draftInferenceUrl(draft)}</code>
            </p>
          )}
          <Row
            label="Harnesses"
            hint="Which harnesses a project may use this connection with. Copilot means GitHub Copilot, with or without a terminal, and Copilot ACP."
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
            <ToggleRow
              key={family}
              label={`Limit ${FAMILY_LABELS[family]} to selected models`}
              hint={`Off: every gateway model ${FAMILY_LABELS[family]} can use is offered. On: only the models you tick below.`}
            >
              <Switch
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
            </ToggleRow>
          ))}
          {canShare && !connection && (
            <ToggleRow
              label="Shared with everyone"
              hint="Everyone can use a shared connection in their projects. Only admins can create one."
            >
              <Switch
                aria-label="Shared with everyone"
                {...settingsControlProps(MODEL_CONNECTIONS_ENTRY, "shared")}
                checked={draft.shared}
                onCheckedChange={(checked) => setDraft((prev) => withShared(prev, checked))}
              />
            </ToggleRow>
          )}
        </div>
      </SettingsGroup>
      <SettingsGroup title="Keys" testId="mc-keys">
        <div className="flex flex-col gap-4">
          {passthroughOffered(draft) && (
            <Row
              label="Use a passthrough key for"
              hint="These harnesses keep your own sign-in. The passthrough key only tells the gateway who you are."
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
                {REPORTING_KEY_LABEL} (optional)
                {storedBudgetKey && (
                  <code className="ml-2 font-normal text-muted-foreground text-sm">
                    {storedBudgetKey}
                  </code>
                )}
              </summary>
              <div className="mt-3">
                <SecretField
                  id="mc-budget-key"
                  part="budgetKey"
                  label={REPORTING_KEY_LABEL}
                  hint={reportingKeyHint(draft)}
                  replaceable={draft.backend === "archestra"}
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
        limited={draft.modelAllowlists ?? []}
        unsaved={unsaved}
        onChange={(models) => set("models", models)}
      />
      {saveError && (
        <p className="text-destructive text-ui" role="alert" data-testid="mc-save-error">
          {saveError}
        </p>
      )}
      {/* The form's last element, in the page flow: nothing renders below the actions. */}
      <div className="flex flex-col gap-2 border-border border-t pt-4" data-testid="mc-actions">
        {problem && (
          <p id="mc-problem" className="text-right text-muted-foreground text-sm">
            {problem}
          </p>
        )}
        <div className="flex justify-end gap-2">
          <Button
            {...settingsControlProps(MODEL_CONNECTIONS_ENTRY, "cancel")}
            type="button"
            variant="ghost"
            onClick={cancel}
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
            aria-describedby={problem ? "mc-problem" : undefined}
          >
            {connection ? "Save changes" : "Create connection"}
          </Button>
        </div>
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
  const deleteButton = useRef<HTMLButtonElement>(null);
  const autoWarning = autoModelWarning(connection, "list");
  // The keys are masked on the edit form, which labels each one; the list shows what they do.
  return (
    <li
      id={`connection-${connection.id}`}
      className="flex flex-col py-3"
      data-testid={`managed-connection-${connection.id}`}
    >
      <div className="flex items-start justify-between gap-4">
        <span className="flex min-w-0 flex-wrap items-center gap-2 font-medium text-ui">
          {connection.name}
          <Badge variant={connection.scope === "shared" ? "secondary" : "outline"}>
            {connection.scope === "shared" ? "Shared" : "Personal"}
          </Badge>
        </span>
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
              ref={deleteButton}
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
      </div>
      <span className="break-words text-muted-foreground text-sm" data-testid="mc-row-url">
        {BACKEND_LABELS[connection.backend]} ·{" "}
        {connection.base_url ?? connection.gateway_url + connection.route}
      </span>
      <span className="text-muted-foreground text-sm" data-testid="mc-row-access">
        {keySummary(connection)}
      </span>
      {/* Without a model of its own, a connection on people's sign-ins has nothing to count. */}
      {!(passthroughOnly(connection) && connection.models.length === 0) && (
        <span className="text-muted-foreground text-sm" data-testid="mc-row-models">
          {modelCountLabel(connection.models)}
        </span>
      )}
      {autoWarning && <ConnectionWarning>{autoWarning}</ConnectionWarning>}
      {connection.passthrough_families.includes("copilot") &&
        hosts?.map((host) => {
          if (host.status !== "online") return null;
          const warning = connectionModeCopy(host.harness_accounts?.copilot, host.name);
          return warning && <ConnectionWarning key={host.host_id}>{warning}</ConnectionWarning>;
        })}
      <Dialog
        open={confirming}
        onOpenChange={(open) => {
          if (!open && !remove.isPending) setConfirming(false);
        }}
      >
        <DialogContent
          {...settingsRowOverlayProps(MODEL_CONNECTIONS_ENTRY, "connections", "delete")}
          onCloseAutoFocus={(event) => {
            event.preventDefault();
            deleteButton.current?.focus();
          }}
        >
          <DialogHeader>
            <DialogTitle>Delete {connection.name}?</DialogTitle>
            <DialogDescription>
              Projects that use this connection lose their model access. This cannot be undone.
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
                    writeJson(listedModelsKey(connection.id), null);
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

/** The Model connections settings page. */
export function ManagedConnectionsSettings() {
  const canShare = useCanManageShared();
  const query = useManagedConnections();
  const { data: hasGatewayList } = useHasGatewayList();
  const { data } = query;
  const [editing, setEditing] = useState<ManagedConnection | "new" | null>(null);
  const opener = useRef<string | null>(null);
  useEffect(() => {
    if (editing !== null || opener.current === null) return;
    document.querySelector<HTMLElement>(opener.current)?.focus();
    opener.current = null;
  }, [editing]);
  const { data: hosts } = useHosts({
    enabled:
      editing === null && !!data?.some((row) => row.passthrough_families.includes("copilot")),
  });

  let body: React.ReactNode;
  if (data === undefined && query.isError) {
    body = (
      <ForkLoadFailed what="model connections">
        <Button
          {...settingsControlProps(MODEL_CONNECTIONS_ENTRY, "retry")}
          type="button"
          variant="outline"
          size="sm"
          onClick={() => void query.refetch()}
        >
          Try again
        </Button>
      </ForkLoadFailed>
    );
  } else if (data === undefined) {
    body = (
      <p className="text-muted-foreground text-sm" data-testid="connections-loading">
        Loading connections…
      </p>
    );
  } else if (data === null) {
    body = (
      <p className="text-muted-foreground text-sm" data-testid="connections-unavailable">
        Model connections are not set up on this server. Ask your administrator to turn on
        credential encryption (<code>OMNIGENT_CREDENTIAL_CIPHER</code>).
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
  } else if (data.length === 0) {
    body = (
      <p className="text-muted-foreground text-sm" data-testid="connections-empty">
        No connections yet. Create one to give projects model access through a gateway.
      </p>
    );
  } else {
    body = (
      <SettingsDataRegion entry={MODEL_CONNECTIONS_ENTRY} region="connections">
        <ul className="divide-y divide-border">
          {data.map((connection) => (
            <ConnectionRow
              key={connection.id}
              connection={connection}
              hosts={hosts}
              canChange={connection.scope === "personal" || canShare}
              onEdit={() => {
                opener.current = `[id="connection-${connection.id}"] [data-settings-row-action=edit]`;
                setEditing(connection);
              }}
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
      <p className="mt-1 text-sm text-muted-foreground">{MODEL_CONNECTIONS_ENTRY.description}</p>
      <div className="mt-6">
        <SettingsGroup title="Gateway connections">
          <div className="flex flex-col gap-4">
            {ready && hasGatewayList === false && (
              <p
                className="text-muted-foreground text-sm"
                data-testid="connections-no-gateway-list"
              >
                No gateway list is set: sessions can use any https gateway.
              </p>
            )}
            {body}
            {ready && (
              <div>
                <Button
                  {...settingsControlProps(MODEL_CONNECTIONS_ENTRY, "new")}
                  data-testid="connection-new"
                  type="button"
                  size="sm"
                  onClick={() => {
                    opener.current = "[data-testid=connection-new]";
                    setEditing("new");
                  }}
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

/** The page as Settings shows it, in the same scroll area as the other sections. */
export function ManagedConnectionsPage() {
  return (
    <PageScroll
      maxWidthClassName="max-w-4xl"
      contentClassName="px-4 md:px-8"
      extraBottom="2.5rem"
      className="[scrollbar-gutter:stable]"
    >
      <ManagedConnectionsSettings />
    </PageScroll>
  );
}
