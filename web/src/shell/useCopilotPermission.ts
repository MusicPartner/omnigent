import { useState } from "react";
import { isFeatureEnabled, type ServerInfo } from "@/lib/capabilities";
import { isCopilotAccountHarness } from "@/lib/forkCopilotAccount";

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

interface Selection {
  harness: string;
  permission?: Option;
  execution?: Option;
}

export function useCopilotPermission(info: ServerInfo | "loading", harness: string | null) {
  const [selection, setSelection] = useState<Selection | null>(null);
  if (
    !harness ||
    // The terminal Copilot asks in its own pane and takes no mode at creation.
    harness === "copilot-native" ||
    !isFeatureEnabled(info, "unattended_sessions") ||
    !(
      isCopilotAccountHarness(harness) ||
      harness === "claude-sdk" ||
      harness === "codex" ||
      (harness.startsWith("acp:") && harness.length > 4)
    )
  ) {
    return null;
  }

  const copilot = isCopilotAccountHarness(harness);
  const options = copilot ? COPILOT_OPTIONS : REVIEW_OPTIONS;
  const current = selection?.harness === harness ? selection : null;
  const permission = current?.permission ?? options[0];
  const execution = current?.execution ?? EXECUTION_OPTIONS[0];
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
          options: EXECUTION_OPTIONS,
          onSelect: (value: string) => select(value, EXECUTION_OPTIONS, "execution"),
        }
      : null,
  };
}
