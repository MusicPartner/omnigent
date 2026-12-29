// What the project settings dialog needs because its connections save on their own.

import { useCallback, useRef, useState } from "react";
import { useProjectConfig } from "@/hooks/useConversations";
import { withoutConnections } from "@/lib/connectionsForm";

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
  // The dialog's Save closes through the callback from when it was pressed, so read a ref.
  const latestUnsaved = useRef(false);
  const onUnsavedChange = useCallback((next: boolean) => {
    latestUnsaved.current = next;
    setUnsaved(next);
  }, []);
  return {
    unsaved,
    saving,
    /** The section's props that report to the dialog. */
    section: { onUnsavedChange, onSavingChange: setSaving },
    onOpenChange: (open: boolean) => {
      const question = "Discard your unsaved connection changes?";
      if (!open && latestUnsaved.current && !window.confirm(question)) return;
      onOpenChange(open);
    },
  };
}
