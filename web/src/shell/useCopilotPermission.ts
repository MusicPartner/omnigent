import { useState } from "react";
import { isFeatureEnabled, type ServerInfo } from "@/lib/capabilities";
import { isCopilotAccountHarness } from "@/lib/forkCopilotAccount";

const OPTIONS = [
  { value: "manual", label: "Manual" },
  { value: "assisted", label: "Assisted" },
] as const;

export function useCopilotPermission(info: ServerInfo | "loading", harness: string | null) {
  const [selection, setSelection] = useState<{
    harness: string;
    option: (typeof OPTIONS)[number];
  } | null>(null);
  if (
    !harness ||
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

  const option = selection?.harness === harness ? selection.option : OPTIONS[0];
  return {
    createFields:
      option.value === "manual" && !isCopilotAccountHarness(harness)
        ? {}
        : { permission_mode: option.value },
    picker: {
      harness,
      label: "Permission mode",
      value: option.label,
      selectedValue: option.value,
      options: OPTIONS,
      onSelect(value: string) {
        const next = OPTIONS.find((item) => item.value === value);
        if (next) setSelection({ harness, option: next });
      },
    },
  };
}
