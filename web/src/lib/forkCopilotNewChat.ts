/** What New Chat offers for GitHub Copilot in a terminal: its models, and the efforts of each. */
import { useMemo } from "react";
import { useHostModelOptions } from "@/hooks/useHosts";
import { codexEffortLevelsForModel } from "@/lib/codexNativeModels";
import { defaultModelLabel, normalizeEffortLabel } from "@/lib/composerModelLabel";
import type { NativeModelOption } from "@/lib/types";

const HARNESS = "copilot-native";
const NO_MODELS: readonly NativeModelOption[] = [];

/** The catalog of an agent without a terminal, as `usePickerHarnessModels` returns it. */
interface OtherCatalog {
  /** The models of the project's Copilot connection, which replace the account's. */
  copilot: NativeModelOption[] | undefined;
  models: readonly NativeModelOption[];
  loading: boolean;
}

/**
 * Copilot's models: the project connection's, else the sandbox's or the account's. `models`,
 * `loading` and `error` are those of *selected* where it is no harness that New Chat names itself.
 */
export function useNewChatCopilotModels(
  selected: string | null,
  other: OtherCatalog,
  {
    hostId,
    enabled,
    sandboxSelected,
    sandboxCatalog,
  }: {
    hostId: string | null;
    enabled: boolean;
    sandboxSelected: boolean;
    sandboxCatalog: NativeModelOption[] | null | undefined;
  },
) {
  const isCopilot = selected === HARNESS;
  const { data, isLoading, error } = useHostModelOptions(hostId, HARNESS, enabled, {
    poll: isCopilot,
  });
  const options = useMemo(
    () => other.copilot ?? (sandboxSelected ? sandboxCatalog : data) ?? [],
    [other.copilot, data, sandboxSelected, sandboxCatalog],
  );
  return {
    options,
    hostOptions: data,
    /** Copilot's models while it is selected, else none. */
    selectedOptions: isCopilot ? options : NO_MODELS,
    models: isCopilot ? options : other.models,
    loading: isCopilot ? isLoading : other.loading,
    error: isCopilot ? error : null,
  };
}

/** *model* if *options* lists it, else "" for the default. */
export function listedCopilotModel(
  options: readonly NativeModelOption[],
  model: string | null | undefined,
): string {
  return model != null && options.some(({ id }) => id === model) ? model : "";
}

/** *effort* while *model*, or the default model for "", offers it, else "". */
export function offeredCopilotEffort(
  options: readonly NativeModelOption[],
  model: string,
  effort: string | null | undefined,
): string {
  const effective = model || options.find((option) => option.isDefault)?.id;
  return effort != null && codexEffortLevelsForModel(options, effective).includes(effort)
    ? effort
    : "";
}

/** The model and effort rows of the settings that New Chat sums up on its picker. */
export function copilotSummaryRows(
  options: readonly NativeModelOption[],
  model: string,
  effort: string,
): { label: string; value: string }[] {
  const shownEffort = normalizeEffortLabel(effort);
  return [
    {
      label: "Model",
      value: options.find(({ id }) => id === model)?.displayName ?? defaultModelLabel(options),
    },
    ...(shownEffort ? [{ label: "Effort", value: shownEffort }] : []),
  ];
}
