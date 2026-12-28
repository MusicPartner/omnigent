import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { isFeatureEnabled, type ServerInfo } from "@/lib/capabilities";
import { isCopilotAccountHarness } from "@/lib/forkCopilotAccount";
import { builtinHarness } from "@/lib/harnessRows";
import { authenticatedFetch } from "@/lib/identity";

interface Option {
  value: string;
  label: string;
}

/** Who answers a policy's question; the other harnesses' own permission prompts are not affected. */
const REVIEW_OPTIONS: readonly Option[] = [
  { value: "manual", label: "Ask me" },
  { value: "assisted", label: "Refuse if I’m away" },
];
const COPILOT_OPTIONS: readonly Option[] = [
  { value: "manual", label: "Manual" },
  { value: "assisted", label: "Assisted" },
  { value: "allow-all", label: "Allow all" },
];
const EXECUTION_OPTIONS: readonly Option[] = [
  { value: "agent", label: "Agent" },
  { value: "plan", label: "Plan" },
  { value: "autopilot", label: "Autopilot" },
];

/** The modes a harness takes, as its row in `/v1/harnesses` declares them. */
interface DeclaredModes {
  permission_modes?: string[];
  execution_modes?: string[];
  /** The only permission mode the harness runs autopilot with; the server refuses the others. */
  autopilot_permission_mode?: string;
}

async function fetchDeclaredModes(): Promise<Record<string, DeclaredModes>> {
  const response = await authenticatedFetch("/v1/harnesses");
  if (!response.ok) throw new Error(`${response.status} ${response.statusText}`);
  const { data = [] } = (await response.json()) as {
    data?: { id: string; capabilities?: DeclaredModes }[];
  };
  return Object.fromEntries(data.map((row) => [row.id, row.capabilities ?? {}]));
}

interface Selection {
  harness: string;
  permission?: Option;
  execution?: Option;
}

export function useCopilotPermission(info: ServerInfo | "loading", harness: string | null) {
  const [selection, setSelection] = useState<Selection | null>(null);
  const enabled = isFeatureEnabled(info, "unattended_sessions");
  const copilot = harness !== null && isCopilotAccountHarness(harness);
  const { data: declaredModes } = useQuery({
    queryKey: ["copilot-declared-modes"],
    queryFn: fetchDeclaredModes,
    staleTime: 30_000,
    enabled: enabled && copilot,
  });
  const declared = harness ? declaredModes?.[builtinHarness(harness)] : undefined;
  if (
    !harness ||
    !enabled ||
    // An older server declares no modes, and refuses them for the terminal.
    (harness === "copilot-native" && !declared?.permission_modes) ||
    !(
      copilot ||
      harness === "claude-sdk" ||
      harness === "codex" ||
      (harness.startsWith("acp:") && harness.length > 4)
    )
  ) {
    return null;
  }

  const offered = (choices: readonly Option[], modes?: string[]) =>
    modes ? choices.filter((choice) => modes.includes(choice.value)) : choices;
  const options = copilot ? offered(COPILOT_OPTIONS, declared?.permission_modes) : REVIEW_OPTIONS;
  const current = selection?.harness === harness ? selection : null;
  const permission = current?.permission ?? options[0];
  const needed = declared?.autopilot_permission_mode;
  const autopilot = !needed || permission.value === needed;
  const executions = offered(EXECUTION_OPTIONS, declared?.execution_modes).filter(
    (choice) => autopilot || choice.value !== "autopilot",
  );
  const execution =
    executions.find((choice) => choice === current?.execution) ?? EXECUTION_OPTIONS[0];
  const select = (value: string, choices: readonly Option[], key: "permission" | "execution") => {
    const next = choices.find((item) => item.value === value);
    if (next) setSelection({ ...current, harness, [key]: next });
  };
  return {
    createFields: {
      ...(permission.value === "manual" && !copilot ? {} : { permission_mode: permission.value }),
      ...(copilot && execution.value !== "agent" ? { execution_mode: execution.value } : {}),
    },
    picker: {
      harness,
      label: copilot ? "Permission mode" : "When a policy asks",
      value: permission.label,
      selectedValue: permission.value,
      options,
      onSelect: (value: string) => select(value, options, "permission"),
    },
    executionPicker: copilot
      ? {
          harness,
          label: "Execution mode",
          value: execution.label,
          selectedValue: execution.value,
          options: executions,
          onSelect: (value: string) => select(value, executions, "execution"),
        }
      : null,
  };
}
