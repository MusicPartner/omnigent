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

/**
 * Wake a sleeping session's runner without sending a message.
 *
 * The workspace panels refetch once the launch call returns and again when the
 * runner-online state flips to connected, so the panel fills in on its own.
 */
export function useWakeRunner(conversationId: string) {
  const refetchWorkspace = useRefetchWorkspace(conversationId);
  const runnerOnline = useSessionRunnerOnline(conversationId);
  const wasOnline = useRef(runnerOnline);

  const wake = useMutation({
    mutationFn: async () => {
      const response = await authenticatedFetch(
        `/v1/sessions/${encodeURIComponent(conversationId)}/runner/wake`,
        { method: "POST" },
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
