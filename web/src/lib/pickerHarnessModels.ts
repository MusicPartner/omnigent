/**
 * Fork feature (upstream candidate): host model catalogs for the picker's SDK and ACP harness
 * entries (built-in Copilot, host-advertised `acp:<slug>` agents), which have no native CLI.
 */
import type { AvailableAgent } from "@/hooks/useAvailableAgents";
import { useQuery } from "@tanstack/react-query";

import { useHostModelOptions } from "@/hooks/useHosts";
import { useHarnessEffortFamilies } from "@/lib/agentLabels";
import { getOmnigentServerIdentity } from "@/lib/host";
import { authenticatedFetch } from "@/lib/identity";
import {
  compactModelTriggerLabel,
  defaultModelLabel,
  nativeModelLabel,
  normalizeEffortLabel,
} from "@/lib/composerModelLabel";
import { isPickerSdkHarnessAgent } from "@/lib/pickerSdkHarnesses";
import { effortLevelsForFamily } from "@/lib/sessionCapabilities";
import type { NativeModelOption } from "@/lib/types";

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
  if (!res.ok) throw new Error(`${res.status} ${res.statusText}`);
  const body = (await res.json()) as { models?: NativeModelOption[] };
  return body.models ?? [];
}

/** Harness id whose host catalog backs this entry's Models list, or null for other agents. */
export function pickerModelHarness(agent: PickerAgent | null | undefined): string | null {
  if (agent?.harness == null || agent.mine) return null;
  return isPickerSdkHarnessAgent(agent) || agent.harness.startsWith("acp:") ? agent.harness : null;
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
): { value: string; label: string }[] {
  return effortLevelsForFamily(family).map((value) => ({
    value,
    label: normalizeEffortLabel(value),
  }));
}

/**
 * Loads the selected entry's host model catalog and effort ladder.
 *
 * @param agent - Selected picker entry.
 * @param hostId - Selected host, or null.
 * @param enabled - Whether the host is online and eligible.
 */
export function usePickerHarnessModels(
  agent: PickerAgent | null | undefined,
  hostId: string | null,
  enabled: boolean,
) {
  const harness = pickerModelHarness(agent);
  const acpSlug = harness?.startsWith(ACP_PREFIX) ? harness.slice(ACP_PREFIX.length) : null;
  const sdk = useHostModelOptions(
    hostId,
    harness ?? "",
    enabled && harness !== null && acpSlug === null,
  );
  // The generic route reduces `acp:<slug>` to `acp`, so ACP agents use the slug-keeping route.
  const acp = useQuery({
    queryKey: ["host-acp-model-options", hostId, acpSlug, getOmnigentServerIdentity()],
    queryFn: () => fetchAcpModelOptions(hostId as string, acpSlug as string),
    enabled: enabled && hostId !== null && acpSlug !== null,
    staleTime: 60_000,
    retry: 1,
  });
  const { data, isLoading } = acpSlug !== null ? acp : sdk;
  const families = useHarnessEffortFamilies(harness !== null);
  const models = harness !== null && data ? data : NO_MODELS;
  return {
    harness,
    models,
    loading: harness !== null && isLoading,
    effortOptions: harness !== null ? pickerHarnessEffortOptions(families[harness]) : [],
  };
}
