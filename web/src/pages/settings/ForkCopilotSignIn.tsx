// What the shared sign-in dialog says about GitHub Copilot in its own words (fork feature).

import type { ReactNode } from "react";
import { DialogDescription } from "@/components/ui/dialog";
import type { HarnessAccount } from "@/hooks/useHosts";
import {
  copilotOtherSignIns,
  copilotTokenBeforeLogin,
  usedCopilotAccount,
} from "@/lib/forkCopilotAccount";

interface CopilotAccountProps {
  account: HarnessAccount | undefined;
  harness: string;
  hostName: string;
}

/** What "Sign out and switch" ends on the machine, and what stays. */
export function CopilotSwitchConfirm({ account, harness, hostName }: CopilotAccountProps) {
  const others = copilotOtherSignIns(account, harness);
  return (
    <>
      <DialogDescription>
        {hostName} is signed in to GitHub as{" "}
        <span className="font-medium text-foreground">
          {usedCopilotAccount(account, harness) ?? "the current account"}
        </span>
        .
      </DialogDescription>
      <div className="rounded-xl border border-amber-500/30 bg-amber-500/10 p-3 text-sm">
        Switching signs this machine out of that account, also for the <code>copilot</code> program
        in a terminal. Every session on {hostName} that uses Copilot's own sign-in will use the new
        account. Running sessions may need to be started again.
      </div>
      <p className="text-sm text-muted-foreground">
        {others && `Not signed out: ${others}. `}A sign-in of the GitHub CLI stays too, and sessions
        use it while Copilot has none of its own.
      </p>
    </>
  );
}

/** Says that a stored token or a variable goes before a sign-in with the code. */
export function CopilotTokenNote({ account, harness, hostName }: CopilotAccountProps) {
  const token = copilotTokenBeforeLogin(account, harness);
  if (token === null) return null;
  return (
    <p role="status" className="text-sm text-amber-700 dark:text-amber-300">
      The {token} goes before a sign-in with your account. Sessions on {hostName} use it until it is
      replaced or removed.
    </p>
  );
}

/** Why the sign-in or the sign-out failed, and the command that does it in a terminal. */
export function CopilotSignInFailed({
  error,
  hostName,
  children,
}: {
  error: string;
  hostName: string;
  /** The command, with its copy button. */
  children: ReactNode;
}) {
  return (
    <>
      <DialogDescription>
        GitHub Copilot on {hostName} is not signed in with a new account.
      </DialogDescription>
      <div className="rounded-xl border border-destructive/30 bg-destructive/5 px-3.5 py-2.5 text-sm text-destructive">
        {error || "The sign-in did not complete."}
      </div>
      <p className="text-sm">You can also sign in with this command in a terminal there.</p>
      {children}
    </>
  );
}
