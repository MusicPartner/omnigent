import type { ReactNode } from "react";

/** A setting that is on or off: its label and hint, and its switch at the right edge. */
export function ToggleRow({
  label,
  hint,
  children,
}: {
  label: string;
  hint: string;
  /** The switch, with `aria-label` when the hint should not be part of its name. */
  children: ReactNode;
}) {
  return (
    <label className="flex items-center justify-between gap-4">
      <span className="flex min-w-0 flex-col">
        <span className="font-medium text-ui">{label}</span>
        <span className="text-muted-foreground text-sm">{hint}</span>
      </span>
      {children}
    </label>
  );
}
