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
    <RunnerAsleepHint
      onWake={() => wake.mutate()}
      waking={wake.isPending}
      wakeFailed={wake.isError}
    />
  );
}
