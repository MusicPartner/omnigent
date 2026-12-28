// What the project settings dialog needs because its connections save on their own.

import { useRef, useState } from "react";

function withoutConnections(config: object | undefined): string | undefined {
  if (config === undefined) return undefined;
  return JSON.stringify(
    Object.entries(config)
      .filter(([key]) => key !== "connections")
      .sort(([a], [b]) => a.localeCompare(b)),
  );
}

/**
 * `query`, with its `data` held while only the connections change, so saving a connection
 * does not refill the dialog's fields over unsaved edits.
 */
export function useSettingsQuery<Query extends { data: object | undefined }>(query: Query): Query {
  const held = useRef(query.data);
  if (withoutConnections(held.current) !== withoutConnections(query.data)) {
    held.current = query.data;
  }
  return { ...query, data: held.current };
}

/** The dialog's `onOpenChange`, asking before it drops an unsaved connection. */
export function useUnsavedConnectionGuard(onOpenChange: (open: boolean) => void) {
  const [unsaved, setUnsaved] = useState(false);
  return {
    unsaved,
    setUnsaved,
    onOpenChange: (open: boolean) => {
      if (!open && unsaved && !window.confirm("Discard your unsaved connection changes?")) return;
      onOpenChange(open);
    },
  };
}
