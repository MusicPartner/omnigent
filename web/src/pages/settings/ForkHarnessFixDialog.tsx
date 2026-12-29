// The fix dialog of a harness page, with the fork's own step for switching a Copilot account.

import { useEffect, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { showToast } from "@/components/ui/toast";
import { refreshHarnessesOnHost } from "@/hooks/useHosts";
import {
  COPILOT_LOGIN_COMMAND,
  isCopilotAccountHarness,
  usedCopilotAccount,
} from "@/lib/forkCopilotAccount";
import { harnessAccountKey } from "@/lib/nativeHarnessModes";
import { CommandRow, HarnessFixDialog, type HarnessFixDialogProps } from "./HarnessFixDialog";
import { SETTINGS_NO_TOOLTIP, useSettingsOverlayParts } from "./search/settingsOwnership";

export function ForkHarnessFixDialog(props: HarnessFixDialogProps) {
  const own = props.mode === "switch" && isCopilotAccountHarness(props.harness);
  return own ? <SwitchCopilotAccount {...props} /> : <HarnessFixDialog {...props} />;
}

/**
 * Copilot has no command to sign out, so the person signs in with another account. The harness is
 * ready all along: only another account than the one at the start means that it worked.
 */
function SwitchCopilotAccount({
  open,
  onOpenChange,
  host,
  harness,
  harnessLabel,
  onFixed,
}: HarnessFixDialogProps) {
  const parts = useSettingsOverlayParts();
  const accountKey = harnessAccountKey(harness);
  const [before] = useState(() => usedCopilotAccount(host.harness_accounts?.[accountKey], harness));
  const [checking, setChecking] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const closed = useRef(false);
  useEffect(() => {
    closed.current = false;
    return () => {
      closed.current = true;
    };
  }, []);

  const checkAgain = async () => {
    setChecking(true);
    setProblem(null);
    try {
      const result = await refreshHarnessesOnHost(host.host_id);
      if (closed.current) return;
      const after = usedCopilotAccount(result.harness_accounts?.[accountKey], harness);
      if (after === null) {
        setProblem(`${host.name} reports no GitHub account.`);
      } else if (after.toLowerCase() === before?.toLowerCase()) {
        setProblem(`The account on ${host.name} is still ${after}.`);
      } else {
        onFixed({
          configuredHarnesses: result.configured_harnesses,
          gatewayInference: result.gateway_inference,
          harnessAccounts: result.harness_accounts,
        });
        showToast(`${harnessLabel} now uses ${after} on ${host.name}`);
        onOpenChange(false);
      }
    } catch (reason) {
      if (closed.current) return;
      setProblem(reason instanceof Error ? reason.message : "Couldn’t check the account.");
    } finally {
      if (!closed.current) setChecking(false);
    }
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent {...parts.overlay()}>
        <DialogHeader>
          <DialogTitle>Switch {harnessLabel} account</DialogTitle>
        </DialogHeader>
        <DialogDescription>
          Run this in a terminal on {host.name} and sign in with the other account, then come back.
        </DialogDescription>
        <CommandRow command={COPILOT_LOGIN_COMMAND} part="copyLoginCommand" />
        <p className="text-sm text-muted-foreground">
          Every new session on {host.name} that uses GitHub Copilot without a model connection will
          use the new account.
        </p>
        {problem && (
          <p role="status" className="text-sm text-destructive">
            {problem}
          </p>
        )}
        <DialogFooter>
          <Button
            variant="outline"
            data-settings-dialog-action="Close"
            onClick={() => onOpenChange(false)}
          >
            Close
          </Button>
          <Button
            {...parts.control("checkAgain", {
              ...SETTINGS_NO_TOOLTIP,
              name: checking ? { alternative: "checking" } : undefined,
              outside: {},
            })}
            disabled={checking}
            onClick={() => void checkAgain()}
          >
            {checking ? "Checking…" : "Check again"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
