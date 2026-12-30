import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { isCopilotAccountHarness } from "@/lib/forkCopilotAccount";
import { copilotModeName } from "@/lib/forkCopilotModes";
import { builtinHarness } from "@/lib/harnessRows";
import { authenticatedFetch } from "@/lib/identity";
import type { HarnessOptions } from "@/lib/modePreferences";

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

/** What a person last picked for the harness, and how to keep a new pick. */
interface PickMemory {
  options: HarnessOptions;
  remember: (options: HarnessOptions) => void;
}

const NO_MEMORY: PickMemory = { options: {}, remember: () => undefined };
/** Where the picks are kept: the mode under the same name as for Claude Code and Codex. */
const MEMORY_KEYS = { permission: "mode", execution: "execution" } as const;
// These work on without asking, so a person picks them again for each session.
const NOT_REMEMBERED = new Set(["allow-all", "autopilot"]);

export function useCopilotPermission(
  harness: string | null,
  { options: remembered, remember }: PickMemory = NO_MEMORY,
) {
  const [selection, setSelection] = useState<Selection | null>(null);
  const copilot = harness !== null && isCopilotAccountHarness(harness);
  const { data: declaredModes } = useQuery({
    queryKey: ["copilot-declared-modes"],
    queryFn: fetchDeclaredModes,
    staleTime: 30_000,
    enabled: copilot,
  });
  const declared = harness ? declaredModes?.[builtinHarness(harness)] : undefined;
  if (
    !harness ||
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
  const kept = (choices: readonly Option[], key: keyof typeof MEMORY_KEYS) => {
    const value = copilot ? remembered[MEMORY_KEYS[key]] : undefined;
    return choices.find((item) => item.value === value && !NOT_REMEMBERED.has(item.value));
  };
  const permission = current?.permission ?? kept(options, "permission") ?? options[0];
  const needed = declared?.autopilot_permission_mode;
  const autopilot = !needed || permission.value === needed;
  const executions = offered(EXECUTION_OPTIONS, declared?.execution_modes).filter(
    (choice) => autopilot || choice.value !== "autopilot",
  );
  const execution =
    executions.find((choice) => choice === (current?.execution ?? kept(executions, "execution"))) ??
    EXECUTION_OPTIONS[0];
  const select = (picks: { permission?: string; execution?: string }, keep = true) => {
    const next = {
      permission: options.find((item) => item.value === picks.permission) ?? permission,
      execution: executions.find((item) => item.value === picks.execution) ?? execution,
    };
    setSelection({ harness, ...next });
    if (!copilot || !keep) return;
    const changed = (["permission", "execution"] as const).filter(
      (key) => picks[key] === next[key].value && !NOT_REMEMBERED.has(next[key].value),
    );
    if (changed.length > 0)
      remember(Object.fromEntries(changed.map((key) => [MEMORY_KEYS[key], next[key].value])));
  };
  const planned = execution.value === "plan";
  return {
    /** The one name of the mode, as a schedule or a project stores it. */
    mode: copilotModeName(permission.value, execution.value),
    /** Pick a mode by that name; `keep` false changes only this composer. */
    selectMode: (mode: string, keep = true) =>
      select(
        mode === "plan"
          ? { permission: "manual", execution: "plan" }
          : { permission: mode, execution: "agent" },
        keep,
      ),
    /** Plan mode in the composer's add menu, in place of the page's own. */
    addMenu: {
      onPlan:
        copilot && executions.some((choice) => choice.value === "plan")
          ? () => select({ execution: planned ? "agent" : "plan" })
          : undefined,
      planActive: planned,
      planLabel: planned ? "Exit Plan mode" : undefined,
    },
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
      onSelect: (value: string) => select({ permission: value }),
    },
    executionPicker: copilot
      ? {
          harness,
          label: "Execution mode",
          value: execution.label,
          selectedValue: execution.value,
          options: executions,
          onSelect: (value: string) => select({ execution: value }),
        }
      : null,
  };
}
