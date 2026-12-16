import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useCallback, useEffect, useRef } from "react";
import { authenticatedFetch } from "@/lib/identity";
import { useSessionRunnerOnline } from "./RunnerHealthProvider";

/** Refetch the session's workspace panels (changes, files, folders, environment). */
function useRefetchWorkspace(conversationId: string) {
  const queryClient = useQueryClient();
  return useCallback(
    () =>
      queryClient.invalidateQueries({
        predicate: ({ queryKey }) =>
          typeof queryKey[0] === "string" &&
          queryKey[0].startsWith("workspace-") &&
          queryKey[1] === conversationId,
      }),
    [queryClient, conversationId],
  );
}

/** Wakes a sleeping session's runner without sending a message. */
export function useWakeRunner(conversationId: string) {
  const refetchWorkspace = useRefetchWorkspace(conversationId);
  const runnerOnline = useSessionRunnerOnline(conversationId);
  const wasOnline = useRef(runnerOnline);

  const wake = useMutation({
    mutationFn: async () => {
      const response = await authenticatedFetch(
        `/v1/sessions/${encodeURIComponent(conversationId)}/runner/wake`,
        // A wake sets no field a newer write could supersede; a 429 means it wasn't taken.
        { method: "POST", retryRateLimited: true },
      );
      if (!response.ok) throw new Error(`Wake failed: ${response.status}`);
    },
    onSuccess: refetchWorkspace,
  });

  useEffect(() => {
    if (runnerOnline === true && wasOnline.current !== true) void refetchWorkspace();
    wasOnline.current = runnerOnline;
  }, [runnerOnline, refetchWorkspace]);

  return wake;
}
