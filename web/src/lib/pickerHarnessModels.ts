/** Host model catalogs for `acp:<slug>` picker entries, and a project's connection models. */
import { useAvailableAgents, type AvailableAgent } from "@/hooks/useAvailableAgents";
import { agentRootName } from "@/lib/forkHarness";
import { isOwnerLevel } from "@/lib/permissionsApi";
import { QueryClient, QueryClientContext, useQuery } from "@tanstack/react-query";

import { useContext, useMemo } from "react";
import { getProject } from "@/lib/projectsApi";
import { useManagedConnections } from "@/hooks/useConnections";
import { readProjectConnection } from "@/lib/connectionsForm";
import type { ConnectionFamily, ManagedConnection } from "@/lib/connectionsApi";
import type { Host } from "@/hooks/useHosts";
import { useHarnessEffortFamilies } from "@/lib/agentLabels";
import { apiErrorFromResponse } from "@/lib/apiError";
import { getOmnigentServerIdentity } from "@/lib/host";
import { authenticatedFetch } from "@/lib/identity";
import { harnessUnavailableReasonOnHost } from "@/lib/harnessSetup";
import { isRetryableRequestError, queryRetryDelay } from "@/lib/queryRetry";
import {
  compactModelTriggerLabel,
  defaultModelLabel,
  nativeModelLabel,
  normalizeEffortLabel,
} from "@/lib/composerModelLabel";
import { effortLevelsForFamily } from "@/lib/sessionCapabilities";
import { forkAcpEffortLevels } from "@/lib/forkHarnessRows";
import { builtinHarness } from "@/lib/harnessRows";
import type { NativeModelOption, Session } from "@/lib/types";

type PickerAgent = Pick<AvailableAgent, "harness" | "mine">;

const NO_MODELS: readonly NativeModelOption[] = [];
const ACP_PREFIX = "acp:";

/** Models one host-defined ACP agent advertises (fork route keeping the `acp:<slug>` key). */
export async function fetchAcpModelOptions(
  hostId: string,
  slug: string,
): Promise<NativeModelOption[]> {
  const res = await authenticatedFetch(
    `/v1/hosts/${encodeURIComponent(hostId)}/acp-model-options/${encodeURIComponent(slug)}`,
  );
  // An ApiError carries the status and Retry-After the query's retry policy reads.
  if (!res.ok) throw await apiErrorFromResponse(res);
  const body = (await res.json()) as { models?: NativeModelOption[] };
  return body.models ?? [];
}

/** Harness id whose host catalog backs this entry's Models list, or null for other agents. */
export function pickerModelHarness(agent: PickerAgent | null | undefined): string | null {
  return agent?.harness?.startsWith(ACP_PREFIX) && !agent.mine ? agent.harness : null;
}

/** Whether the entry takes its model from the host catalog instead of the "Agent SDK" switcher. */
export function isPickerModelHarnessAgent(agent: PickerAgent | null | undefined): boolean {
  return pickerModelHarness(agent) !== null;
}

/** Pill text: the picked model, else the catalog default, else "Default". */
export function pickerHarnessModelSummary(
  models: readonly NativeModelOption[],
  pickedModel: string,
): string {
  const picked = models.find((option) => option.id === pickedModel);
  const label = picked ? nativeModelLabel(picked) : defaultModelLabel(models);
  return compactModelTriggerLabel(label);
}

/**
 * Harness label for an entry in the agent list: its picked model when selected, else "Default".
 * Null for an agent that takes no model from the host catalog.
 */
export function pickerEntryModelSummary(
  agent: PickerAgent,
  selected: boolean,
  models: readonly NativeModelOption[],
  pickedModel: string,
): string | null {
  if (!isPickerModelHarnessAgent(agent)) return null;
  return selected && models.length > 0 ? pickerHarnessModelSummary(models, pickedModel) : "Default";
}

/**
 * The catalog default's model id for a native CLI that launches on its own local default.
 * Pinning it at create keeps the picker and the launched model in agreement.
 */
export function nativeCatalogDefaultModel(
  harness: string | undefined,
  models: readonly NativeModelOption[],
): string | null {
  if (harness !== "claude-native" && harness !== "codex-native") return null;
  const defaultRow = models.find((option) => option.isDefault);
  return defaultRow?.model ?? defaultRow?.id ?? null;
}

/** The picked model to send at create, or null when it is unset or not in the catalog. */
export function pickerHarnessModelOverride(
  agent: PickerAgent | null | undefined,
  models: readonly NativeModelOption[],
  pickedModel: string,
): string | null {
  if (!isPickerModelHarnessAgent(agent) || pickedModel === "") return null;
  return models.some((option) => option.id === pickedModel) ? pickedModel : null;
}

/** Effort choices, only for a harness whose catalog declares an effort family. */
export function pickerHarnessEffortOptions(
  family: string | null | undefined,
  models: readonly NativeModelOption[] = [],
  model: string | null = null,
): { value: string; label: string }[] {
  return (forkAcpEffortLevels(family, models, model) ?? effortLevelsForFamily(family)).map(
    (value) => ({
      value,
      label: normalizeEffortLabel(value),
    }),
  );
}

const projectFamilies: Record<string, ConnectionFamily> = {
  "claude-native": "claude",
  "codex-native": "codex",
  "copilot-native": "copilot",
  "acp:copilot-cli": "copilot",
};

export function projectPickerModels(
  config: object | undefined,
  family: ConnectionFamily,
  connections: ManagedConnection[] | null | undefined,
): NativeModelOption[] | undefined {
  const binding = readProjectConnection(config, family);
  if (binding?.source !== "managed") return undefined;
  const connection = connections?.find((c) => c.id === binding.connectionId);
  if (family !== "copilot" && connection?.passthrough_families?.includes(family)) return undefined;
  const rows = connection?.effective_models?.[family] ?? [];
  const defaultId = rows.find((m) => m.default)?.id ?? rows[0]?.id;
  return rows.map(({ id, display_name }) => ({
    id,
    model: id,
    displayName: display_name || id,
    isDefault: id === defaultId,
  }));
}

// The harnesses without a terminal use a project's connection too, but keep their own models.
const connectionFamilies: Record<string, ConnectionFamily> = {
  ...projectFamilies,
  "claude-sdk": "claude",
  codex: "codex",
  copilot: "copilot",
};

// The schedule form is also rendered without a query client; nothing is read then.
const unused = new QueryClient();

/** The config of *project*, which is its id or the config itself; an id is read when *wanted*. */
function useConfigOf(
  project: string | object | null | undefined,
  wanted: boolean,
  client: QueryClient,
) {
  const projectId = typeof project === "string" ? project : null;
  const read = useQuery(
    {
      // The key and data of `useProjectConfig`.
      queryKey: ["project-config", projectId],
      queryFn: async () => (await getProject(projectId as string)).config ?? {},
      enabled: wanted && projectId !== null && client !== unused,
      staleTime: 30_000,
    },
    client,
  );
  return { read, config: typeof project === "string" ? read.data : (project ?? undefined) };
}

/**
 * *host* as sessions of *project*, its id or config, find it: a harness that the project's connection serves needs
 * no sign-in on the machine. One whose own login the connection passes through still does.
 */
export function useConnectedHost(
  host: Host | undefined,
  project: string | object | null | undefined,
) {
  const client = useContext(QueryClientContext) ?? unused;
  const signedOut = Object.keys(host?.configured_harnesses ?? {}).filter(
    (harness) =>
      host?.configured_harnesses?.[harness] === "needs-auth" &&
      connectionFamilies[builtinHarness(harness)],
  );
  const { config } = useConfigOf(project, signedOut.length > 0, client);
  const pinned = signedOut.filter(
    (harness) =>
      readProjectConnection(config, connectionFamilies[builtinHarness(harness)])?.connectionId,
  );
  const { data } = useManagedConnections(pinned.length > 0, client);
  const served = pinned
    .filter((harness) => {
      const family = connectionFamilies[builtinHarness(harness)];
      const id = readProjectConnection(config, family)?.connectionId;
      const connection = data?.find((candidate) => candidate.id === id);
      return connection && !connection.passthrough_families?.includes(family);
    })
    .join(" ");
  return useMemo(() => {
    if (!host || !served) return host;
    const ready = Object.fromEntries(served.split(" ").map((harness) => [harness, true]));
    return { ...host, configured_harnesses: { ...host.configured_harnesses, ...ready } };
  }, [host, served]);
}

/**
 * *preferred* and the entries that New Chat may start in its place: of the same kind, so never
 * an ACP agent for a terminal, and ready. One that the host doesn't report is not.
 */
export function useReplacements<Entry extends { harness?: string | null }>(
  entries: readonly Entry[],
  preferred: string | null | undefined,
  host: Host | null | undefined,
): Entry[] {
  return useMemo(() => {
    const isAcp = (harness: string | null | undefined) => harness?.startsWith("acp:") ?? false;
    return entries.filter(
      ({ harness }) =>
        harness === preferred ||
        (isAcp(harness) === isAcp(preferred) &&
          harnessUnavailableReasonOnHost(harness, host) === null),
    );
  }, [entries, preferred, host]);
}

/** Whether a host can list a harness's models: it is online and nothing lasting blocks the CLI. */
export function hostListsModels(host: Host | undefined, harness: string | null): boolean {
  if (host?.status !== "online") return false;
  const unavailableReason = harnessUnavailableReasonOnHost(harness, host);
  return unavailableReason === null || unavailableReason === "cli-unresponsive";
}

/**
 * The models of a project's pinned connection for *agent*: `models` replaces the host's list,
 * and is undefined to keep it. *project* is the project's id, or its config as a form holds it.
 * `over` puts the rows into a settings form's model choices.
 */
export function useProjectHarnessModels(
  agent: PickerAgent | null | undefined,
  project: string | object | null | undefined,
) {
  const client = useContext(QueryClientContext) ?? unused;
  const family = agent?.mine ? undefined : projectFamilies[builtinHarness(agent?.harness ?? "")];
  // Without a family no project connection applies, and nothing is read or waited for.
  const { read, config } = useConfigOf(project, family !== undefined, client);
  const managed = useManagedConnections(
    Boolean(family && readProjectConnection(config, family)?.connectionId),
    client,
  );
  const models = useMemo(
    () => family && projectPickerModels(config, family, managed.data),
    [family, config, managed.data],
  );
  return {
    family,
    models,
    /** Undefined when neither the project nor its connection has anything to say. */
    // A project that cannot be read holds nothing up, also while the read is retried.
    loading:
      models !== undefined
        ? managed.isLoading
        : (read.isLoading && read.failureCount === 0) || undefined,
    over: <Choices extends { modelOptions: { id: string; label: string }[] }>(
      choices: Choices,
    ): Choices =>
      models
        ? {
            ...choices,
            modelOptions: models.map(({ id, displayName }) => ({ id, label: displayName ?? id })),
          }
        : choices,
  };
}

/**
 * `useProjectHarnessModels` for the agent a fork runs. A row of the agent list says itself
 * whether it is the person's own; the source's agent is only a name and harness, so the list
 * is asked for that name. *harness* is the one the fork runs, where the agent names none.
 */
export function useForkProjectHarnessModels(
  agent: Pick<AvailableAgent, "name" | "harness"> & Partial<Pick<AvailableAgent, "id" | "mine">>,
  session: Pick<Session, "projectId" | "permissionLevel"> | null | undefined,
  harness: string | null,
) {
  // Not in another person's session, whose agent may carry the name of one of yours.
  const askList =
    agent.id === undefined &&
    projectFamilies[builtinHarness(harness ?? "")] !== undefined &&
    session?.projectId != null &&
    isOwnerLevel(session.permissionLevel);
  const { data } = useAvailableAgents({ enabled: askList });
  const named = askList
    ? data?.filter((row) => agentRootName(row.name) === agentRootName(agent.name))
    : undefined;
  // A name that someone else's agent also carries tells nothing: the connection applies.
  const mine = agent.mine ?? (named?.length && named.every((row) => row.mine) ? true : undefined);
  return useProjectHarnessModels({ harness, mine }, session?.projectId);
}

/**
 * Loads the selected entry's model catalog and effort ladder from *host*, which is undefined
 * for a sandbox and until the host list loads; *hostId* finds the cached models meanwhile.
 * A project's pinned connection replaces the host's models.
 */
export function usePickerHarnessModels(
  agent: PickerAgent | null | undefined,
  host: Host | undefined,
  {
    hostId,
    config,
    pickedModel,
  }: { hostId: string | null; config: object | undefined; pickedModel: string },
) {
  const harness = pickerModelHarness(agent);
  const enabled = hostListsModels(host, harness);
  const {
    family,
    models: project,
    loading: projectLoading,
  } = useProjectHarnessModels(agent, config);
  const acpSlug = harness?.slice(ACP_PREFIX.length) ?? null;
  // The generic route reduces `acp:<slug>` to `acp`, so ACP agents use the slug-keeping route.
  const { data, isLoading } = useQuery({
    queryKey: ["host-acp-model-options", hostId, acpSlug, getOmnigentServerIdentity()],
    queryFn: () => fetchAcpModelOptions(hostId as string, acpSlug as string),
    enabled: enabled && hostId !== null && acpSlug !== null,
    staleTime: 60_000,
    // One more try after a transient failure, none after a lasting refusal.
    retry: (failureCount, error) => failureCount < 1 && isRetryableRequestError(error),
    retryDelay: queryRetryDelay,
  });
  const families = useHarnessEffortFamilies(harness !== null);
  const hostModels = harness !== null && data ? data : NO_MODELS;
  const models = harness !== null && family === "copilot" ? (project ?? hostModels) : hostModels;
  return {
    harness,
    models,
    entrySummary: (entry: PickerAgent, selected: boolean) =>
      pickerEntryModelSummary(entry, selected, models, pickedModel),
    modelOverride: (entry: PickerAgent | null | undefined) =>
      pickerHarnessModelOverride(entry, models, pickedModel),
    claude: family === "claude" ? project : undefined,
    codex: family === "codex" ? project : undefined,
    copilot: harness === null && family === "copilot" ? project : undefined,
    loading: projectLoading ?? (harness !== null && isLoading),
    effortOptions: pickerHarnessEffortOptions(
      harness ? families[builtinHarness(harness)] : null,
      project ?? hostModels,
      pickedModel || null,
    ),
  };
}
