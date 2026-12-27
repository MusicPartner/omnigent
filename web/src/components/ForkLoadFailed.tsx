import type { ReactNode } from "react";

/** What could not be loaded, beside the button that asks for it again. */
export function ForkLoadFailed({
  what,
  children,
}: {
  /** Completes "Couldn't load ...". */
  what: string;
  /** The "Try again" button. */
  children: ReactNode;
}) {
  return (
    <div className="flex flex-wrap items-center gap-3">
      <p className="text-destructive text-ui" role="alert">
        Couldn&apos;t load {what}.
      </p>
      {children}
    </div>
  );
}
