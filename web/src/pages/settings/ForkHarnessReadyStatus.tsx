import { cn } from "@/lib/utils";
import type { SignInStatus } from "@/lib/forkCopilotAccount";

export function ForkHarnessReadyStatus({
  signIn,
  credential,
}: {
  signIn: SignInStatus | null;
  credential?: string;
}) {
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
            ·&nbsp;<span>{credential}</span>
          </span>
        </>
      )}
    </span>
  );
}
