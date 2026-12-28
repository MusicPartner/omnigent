// The ACP agents section of Settings > Harnesses, with the dialog that adds, changes and
// deletes a host's agents. The host writes its own config; a command there runs on the host.

import { type FormEvent, type ReactNode, useId, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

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
import { harnessReportQueryKey } from "@/hooks/useHarnessReport";
import type { Host } from "@/hooks/useHosts";
import { ApiError, apiErrorFromResponse } from "@/lib/apiError";
import { useServerInfo } from "@/lib/CapabilitiesContext";
import { isFeatureEnabled } from "@/lib/capabilities";
import { applyHarnessFixResult } from "@/lib/harnessFix";
import { authenticatedFetch } from "@/lib/identity";

import { ACP_AGENTS_ENTRY } from "./search/catalog/forkSettings";
import { settingsControlProps } from "./search/settingsControl";
import { SettingsItem } from "./search/SettingsItem";
import { SettingsDataRegion, settingsOverlayProps } from "./search/settingsOwnership";

interface AcpAgent {
  id: string;
  name: string;
  command: string;
  model: string | null;
  env_passthrough: string[];
  editable: boolean;
}

interface AcpAgentsReply {
  agents: AcpAgent[];
  configured_harnesses?: Record<string, boolean | string>;
}

type AcpAgentDraft = Pick<AcpAgent, "name" | "command" | "model" | "env_passthrough"> & {
  id: string | null;
};

type View =
  { kind: "list" } | { kind: "edit"; agent: AcpAgent | null } | { kind: "delete"; agent: AcpAgent };

// An old server or host, or someone who may not change the host's agents.
const HIDDEN_STATUSES = [401, 403, 404, 409];

const queryKey = (hostId: string) => ["acp-agents", hostId];

async function acpAgentsRequest(
  hostId: string,
  path = "",
  init?: RequestInit,
): Promise<AcpAgentsReply> {
  const res = await authenticatedFetch(
    `/v1/hosts/${encodeURIComponent(hostId)}/acp-agents${path}`,
    init,
  );
  if (!res.ok) throw await apiErrorFromResponse(res);
  return (await res.json()) as AcpAgentsReply;
}

/** The host's agents; nothing is asked while the host cannot be set up from here. */
function useAcpAgents(host: Host | null) {
  const on = isFeatureEnabled(useServerInfo(), "harness_install");
  const enabled = on && host?.status === "online" && !host.sandbox_provider;
  const query = useQuery({
    queryKey: queryKey(host?.host_id ?? ""),
    queryFn: () => acpAgentsRequest(host?.host_id ?? ""),
    enabled,
  });
  // A host that answers with its reason still gets the button, so the person can read it.
  const refused =
    query.error instanceof ApiError && !HIDDEN_STATUSES.includes(query.error.status)
      ? query.error.message
      : null;
  return {
    shown: enabled && (query.data !== undefined || refused !== null),
    agents: query.data?.agents,
    refused,
  };
}

/** Save or delete on the host, then show the host's new list and readiness. */
function useChangeAcpAgents(hostId: string, onDone: () => void) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (change: { save: AcpAgentDraft } | { delete: string }) =>
      "save" in change
        ? acpAgentsRequest(hostId, "", {
            method: "PUT",
            headers: { "content-type": "application/json" },
            body: JSON.stringify(change.save),
          })
        : acpAgentsRequest(hostId, `/${encodeURIComponent(change.delete)}`, { method: "DELETE" }),
    onSuccess: (reply) => {
      queryClient.setQueryData(queryKey(hostId), reply);
      if (reply.configured_harnesses) {
        applyHarnessFixResult(queryClient, hostId, {
          configuredHarnesses: reply.configured_harnesses,
        });
      }
      void queryClient.invalidateQueries({ queryKey: harnessReportQueryKey(hostId) });
      onDone();
    },
  });
}

/** The grid's ACP agents: their cards, and the way to add, change and delete them. */
export function AcpAgentsSection({
  host,
  cards,
  className,
}: {
  host: Host | null;
  cards: ReactNode[];
  className?: string;
}) {
  const { shown, agents, refused } = useAcpAgents(host);
  const [open, setOpen] = useState(false);
  if (cards.length === 0 && !shown) return null;
  return (
    <section className="mt-6 flex flex-col gap-3" data-testid="harness-acp-rows">
      <h2 className="text-xs font-medium tracking-wide text-muted-foreground uppercase">
        ACP agents
      </h2>
      {shown && host ? (
        <SettingsItem
          entry={ACP_AGENTS_ENTRY}
          className="flex flex-wrap items-center justify-between gap-2"
        >
          <p className="text-sm text-muted-foreground">
            Other coding agents you can run on your hosts.
          </p>
          <Button
            {...settingsControlProps(ACP_AGENTS_ENTRY, "manage")}
            type="button"
            variant="outline"
            size="sm"
            onClick={() => setOpen(true)}
          >
            Manage ACP agents
          </Button>
          <AcpAgentsDialog
            key={host.host_id}
            host={host}
            agents={agents}
            refused={refused}
            open={open}
            onClose={() => setOpen(false)}
          />
        </SettingsItem>
      ) : (
        <p className="text-sm text-muted-foreground">
          Other coding agents you can run on your hosts. To add one, run <code>omni setup</code> on
          the host that should run it.
        </p>
      )}
      <div className={className}>{cards}</div>
    </section>
  );
}

function AcpAgentsDialog({
  host,
  agents,
  refused,
  open,
  onClose,
}: {
  host: Host;
  agents: AcpAgent[] | undefined;
  refused: string | null;
  open: boolean;
  onClose: () => void;
}) {
  const [view, setView] = useState<View>({ kind: "list" });
  // Whether the open form was typed into, and whether closing it is being confirmed.
  const [edited, setEdited] = useState(false);
  const [asking, setAsking] = useState(false);
  const change = useChangeAcpAgents(host.host_id, () => setView({ kind: "list" }));
  const show = (next: View) => {
    change.reset();
    setEdited(false);
    setView(next);
  };
  const close = () => {
    setAsking(false);
    show({ kind: "list" });
    onClose();
  };
  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        if (next || change.isPending) return;
        if (view.kind === "edit" && edited) setAsking(true);
        else close();
      }}
    >
      <DialogContent
        {...settingsOverlayProps(ACP_AGENTS_ENTRY, "manage")}
        className="max-h-[85vh] overflow-y-auto"
      >
        {view.kind === "list" && (
          <>
            <DialogHeader>
              <DialogTitle>ACP agents on {host.name}</DialogTitle>
              <DialogDescription>Commands this host can run as coding agents.</DialogDescription>
            </DialogHeader>
            {refused && <Failure message={refused} />}
            {agents && <AgentList agents={agents} show={show} />}
          </>
        )}
        {view.kind === "edit" && (
          <AgentForm
            agent={view.agent}
            hostName={host.name}
            pending={change.isPending}
            error={change.error?.message ?? null}
            onEdit={() => setEdited(true)}
            onSave={(draft) => change.mutate({ save: draft })}
            onCancel={() => show({ kind: "list" })}
          />
        )}
        <Dialog open={asking} onOpenChange={setAsking}>
          <DialogContent {...settingsOverlayProps(ACP_AGENTS_ENTRY, "manage")}>
            <DialogHeader>
              <DialogTitle>Discard unsaved changes?</DialogTitle>
              <DialogDescription>Your changes have not been saved.</DialogDescription>
            </DialogHeader>
            <DialogFooter>
              <Button
                {...settingsControlProps(ACP_AGENTS_ENTRY, "keepEditing")}
                type="button"
                variant="ghost"
                onClick={() => setAsking(false)}
              >
                Keep editing
              </Button>
              <Button
                {...settingsControlProps(ACP_AGENTS_ENTRY, "discard")}
                type="button"
                variant="destructive"
                onClick={close}
              >
                Discard changes
              </Button>
            </DialogFooter>
          </DialogContent>
        </Dialog>
        {view.kind === "delete" && (
          <>
            <DialogHeader>
              <DialogTitle>Delete {view.agent.name}?</DialogTitle>
              <DialogDescription>
                Sessions that use it on {host.name} will no longer start.
              </DialogDescription>
            </DialogHeader>
            {change.error && <Failure message={change.error.message} />}
            <DialogFooter>
              <Button
                {...settingsControlProps(ACP_AGENTS_ENTRY, "cancel")}
                type="button"
                variant="ghost"
                disabled={change.isPending}
                onClick={() => show({ kind: "list" })}
              >
                Cancel
              </Button>
              <Button
                {...settingsControlProps(ACP_AGENTS_ENTRY, "confirmDelete")}
                type="button"
                variant="destructive"
                loading={change.isPending}
                onClick={() => change.mutate({ delete: view.agent.id })}
              >
                Delete agent
              </Button>
            </DialogFooter>
          </>
        )}
      </DialogContent>
    </Dialog>
  );
}

function Failure({ message }: { message: string }) {
  return (
    <p role="alert" className="text-sm text-destructive">
      {message}
    </p>
  );
}

function AgentList({ agents, show }: { agents: AcpAgent[]; show: (view: View) => void }) {
  return (
    <>
      <SettingsDataRegion entry={ACP_AGENTS_ENTRY} region="agents">
        {agents.length === 0 && <p className="text-sm text-muted-foreground">No agents yet.</p>}
        <ul className="flex flex-col gap-2">
          {agents.map((agent) => (
            <li
              key={agent.id}
              className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-border p-3"
            >
              <div className="min-w-0 flex-1">
                <p className="text-ui font-medium">{agent.name}</p>
                <code className="block text-xs break-all text-muted-foreground">
                  {agent.command}
                </code>
              </div>
              {agent.editable ? (
                <div className="flex gap-1">
                  <Button
                    data-settings-row-action="edit"
                    type="button"
                    variant="ghost"
                    size="sm"
                    onClick={() => show({ kind: "edit", agent })}
                  >
                    Edit
                  </Button>
                  <Button
                    data-settings-row-action="delete"
                    type="button"
                    variant="ghost"
                    size="sm"
                    onClick={() => show({ kind: "delete", agent })}
                  >
                    Delete
                  </Button>
                </div>
              ) : (
                <span className="text-xs text-muted-foreground">Set up on its card</span>
              )}
            </li>
          ))}
        </ul>
      </SettingsDataRegion>
      <DialogFooter>
        <Button
          {...settingsControlProps(ACP_AGENTS_ENTRY, "add")}
          type="button"
          onClick={() => show({ kind: "edit", agent: null })}
        >
          Add agent
        </Button>
      </DialogFooter>
    </>
  );
}

function AgentForm({
  agent,
  hostName,
  pending,
  error,
  onEdit,
  onSave,
  onCancel,
}: {
  agent: AcpAgent | null;
  hostName: string;
  pending: boolean;
  error: string | null;
  onEdit: () => void;
  onSave: (draft: AcpAgentDraft) => void;
  onCancel: () => void;
}) {
  const [name, setName] = useState(agent?.name ?? "");
  const [command, setCommand] = useState(agent?.command ?? "");
  const [model, setModel] = useState(agent?.model ?? "");
  const [variables, setVariables] = useState(agent?.env_passthrough.join(", ") ?? "");
  const id = useId();
  const submit = (event: FormEvent) => {
    event.preventDefault();
    onSave({
      id: agent?.id ?? null,
      name,
      command,
      model: model.trim() || null,
      env_passthrough: variables.split(/[\s,]+/).filter(Boolean),
    });
  };
  const field = (
    part: "name" | "command" | "model" | "variables",
    value: string,
    onChange: (value: string) => void,
    hint: string,
    disabled = false,
  ) => (
    <div className="flex flex-col gap-1">
      <label htmlFor={`${id}-${part}`} className="text-ui font-medium">
        {ACP_AGENTS_ENTRY.parts[part]}
      </label>
      <Input
        {...settingsControlProps(ACP_AGENTS_ENTRY, part)}
        id={`${id}-${part}`}
        aria-describedby={`${id}-${part}-hint`}
        value={value}
        disabled={disabled}
        required={part === "name" || part === "command"}
        autoCapitalize="none"
        autoComplete="off"
        spellCheck={false}
        onChange={(event) => onChange(event.target.value)}
      />
      <p id={`${id}-${part}-hint`} className="text-xs text-muted-foreground">
        {hint}
      </p>
    </div>
  );
  return (
    <form onSubmit={submit} onChange={onEdit} className="flex flex-col gap-3">
      <DialogHeader>
        <DialogTitle>{agent ? `Change ${agent.name}` : "Add an ACP agent"}</DialogTitle>
        <DialogDescription>
          The command runs on {hostName} with your rights. Don’t put keys in it.
        </DialogDescription>
      </DialogHeader>
      {field(
        "name",
        name,
        setName,
        agent
          ? "Sessions find the agent by its name. To rename it, add a new one and delete this one."
          : "As it is shown in Omnigent, such as Gemini CLI.",
        agent !== null,
      )}
      {field("command", command, setCommand, "Such as gemini --experimental-acp.")}
      {field("model", model, setModel, "Leave empty for the agent’s own choice.")}
      {field(
        "variables",
        variables,
        setVariables,
        "Names only, such as XAI_API_KEY. The host’s environment holds the values.",
      )}
      {error && <Failure message={error} />}
      <DialogFooter>
        <Button
          {...settingsControlProps(ACP_AGENTS_ENTRY, "cancel")}
          type="button"
          variant="ghost"
          disabled={pending}
          onClick={onCancel}
        >
          Cancel
        </Button>
        <Button {...settingsControlProps(ACP_AGENTS_ENTRY, "save")} type="submit" loading={pending}>
          Save
        </Button>
      </DialogFooter>
    </form>
  );
}
