import { Button } from "@/components/ui/button";
import { useWakeRunner } from "@/hooks/useWakeRunner";
import { RunnerAsleepHint } from "./RunnerAsleepHint";

/** The asleep hint for a session's workspace panel, with a Wake action for its runner. */
export function RunnerWakeHint({ conversationId }: { conversationId: string | undefined }) {
  if (!conversationId) return <RunnerAsleepHint />;
  return <SessionRunnerWakeHint conversationId={conversationId} />;
}

function SessionRunnerWakeHint({ conversationId }: { conversationId: string }) {
  const wake = useWakeRunner(conversationId);
  return (
    <RunnerAsleepHint waking={wake.isPending} wakingTitle="Waking agent…">
      <Button type="button" size="sm" variant="outline" onClick={() => wake.mutate()}>
        Wake
      </Button>
      {wake.isError && (
        <span role="alert" className="text-destructive">
          Could not wake the agent. Check that its computer is online, then try again.
        </span>
      )}
    </RunnerAsleepHint>
  );
}
