import { useRef, useState } from "react";

import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import type { HarnessAccountProvider } from "@/hooks/useHosts";
import { cn } from "@/lib/utils";
import type { CopilotAccountsEntry } from "./search/catalog/forkSettings";
import { settingsControlProps } from "./search/settingsControl";
import { useSettingsRowReveal } from "./search/SettingsItem";
import { SETTINGS_HIGHLIGHT_CLASS } from "./search/settingsReveal";
import {
  type CopilotAccount,
  copilotAccountLine,
  copilotAccountText,
  type SignInStatus,
} from "@/lib/forkCopilotAccount";

/** "+N more" and, on hover, focus or tap, every account with where its sign-in is. */
function MoreAccounts({
  accounts,
  entry,
}: {
  accounts: readonly CopilotAccount[];
  entry: CopilotAccountsEntry;
}) {
  const [open, setOpen] = useState(false);
  // Set when a tap or pen press finds the list open: that click closes it.
  const closingTap = useRef(false);
  const more = accounts.length - 1;
  // Search reveals this as the entry's row; it sits in the account line, so it is no block.
  const rowRef = useRef<HTMLSpanElement | null>(null);
  useSettingsRowReveal(entry, rowRef);
  return (
    <span ref={rowRef} data-settings-item={entry.id} className={SETTINGS_HIGHLIGHT_CLASS}>
      <Tooltip open={open} onOpenChange={setOpen}>
        <TooltipTrigger asChild>
          <button
            type="button"
            className="rounded-sm underline decoration-dotted underline-offset-2 focus-visible:ring-2 focus-visible:ring-ring/50 focus-visible:outline-none"
            {...settingsControlProps(entry, "all", {
              runtime: String(more),
              variant: more === 1 ? "one" : undefined,
            })}
            onPointerDown={(event) => {
              closingTap.current = open && event.pointerType !== "mouse";
            }}
            // A tap opens or closes the list, not the page of the card around it; preventing the
            // default also keeps the tooltip from closing on a mouse or keyboard click.
            onClick={(event) => {
              event.preventDefault();
              event.stopPropagation();
              setOpen(!closingTap.current);
              closingTap.current = false;
            }}
          >
            +{more} more
          </button>
        </TooltipTrigger>
        {/* A portal's clicks still reach the card's link. */}
        <TooltipContent side="bottom" onClick={(event) => event.stopPropagation()}>
          <ul className="flex flex-col gap-1">
            {accounts.map((account) => {
              const text = copilotAccountText(account);
              return <li key={text}>{text}</li>;
            })}
          </ul>
        </TooltipContent>
      </Tooltip>
    </span>
  );
}

export function ForkHarnessReadyStatus({
  signIn,
  credential,
  providers,
  accountsEntry,
}: {
  signIn: SignInStatus | null;
  credential?: string;
  /** A Copilot harness's sign-ins, when the credential line stands for them. */
  providers?: readonly HarnessAccountProvider[] | null;
  accountsEntry?: CopilotAccountsEntry;
}) {
  const line = providers ? copilotAccountLine(providers) : undefined;
  if (signIn) {
    return (
      <span
        className={cn(
          "text-xs",
          signIn.tone === "warning"
            ? "text-amber-600 dark:text-amber-500"
            : "text-muted-foreground",
        )}
      >
        {signIn.text}
      </span>
    );
  }
  return (
    <span className="text-xs [overflow-wrap:anywhere]">
      <span className="text-green-600 dark:text-green-400">Configured</span>
      {credential && (
        <>
          {" "}
          <span className="text-muted-foreground">
            ·&nbsp;
            <span>
              {line && accountsEntry && line.accounts.length > 1 ? (
                <>
                  {line.head} <MoreAccounts accounts={line.accounts} entry={accountsEntry} />
                  {line.models}
                </>
              ) : (
                credential
              )}
            </span>
          </span>
        </>
      )}
    </span>
  );
}
