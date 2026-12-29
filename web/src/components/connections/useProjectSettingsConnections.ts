// What the project settings dialog needs because its connections save on their own.

import { useRef, useState } from "react";
import { useProjectConfig } from "@/hooks/useConversations";

/** A project config without its connections, for comparing the rest. */
export function withoutConnections(config: object | undefined): string | undefined {
  if (config === undefined) return undefined;
  return JSON.stringify(
    Object.entries(config)
      .filter(([key]) => key !== "connections")
      .sort(([a], [b]) => a.localeCompare(b)),
  );
}

/**
 * `useProjectConfig` for the dialog: its `data` is held while only the connections change, so
 * saving a connection does not refill the fields over unsaved edits.
 */
export function useHeldProjectConfig(projectId: string | null) {
  const query = useProjectConfig(projectId);
  const held = useRef(query.data);
  if (withoutConnections(held.current) !== withoutConnections(query.data)) {
    held.current = query.data;
  }
  return { ...query, data: held.current };
}

/** The dialog's `onOpenChange`, asking before it drops an unsaved connection. */
export function useUnsavedConnectionGuard(onOpenChange: (open: boolean) => void) {
  const [unsaved, setUnsaved] = useState(false);
  const [saving, setSaving] = useState(false);
  return {
    unsaved,
    saving,
    /** The section's props that report to the dialog. */
    section: { onUnsavedChange: setUnsaved, onSavingChange: setSaving },
    onOpenChange: (open: boolean) => {
      if (!open && unsaved && !window.confirm("Discard your unsaved connection changes?")) return;
      onOpenChange(open);
    },
  };
}
