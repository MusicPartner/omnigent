import { useQuery } from "@tanstack/react-query";

import { sessionQueryOptions } from "@/hooks/useSession";
import { useLoadedConversation } from "@/hooks/useSidebarData";

/** Set by the server when a session keeps or loses its connection; see `project_binding.py`. */
const NOTE_LABEL = "omnigent.project_connection_note";

/** Agent info's line on why the session doesn't run on its project's connection. */
export function SessionConnectionNote({ sessionId }: { sessionId: string }) {
  // Moving a session refreshes its sidebar row, not its snapshot; neither read asks the server.
  const row = useLoadedConversation(sessionId);
  const { data: snapshot } = useQuery({ ...sessionQueryOptions(sessionId), enabled: false });
  const note = (row ?? snapshot)?.labels?.[NOTE_LABEL];
  if (!note) return null;
  return (
    <div className="flex flex-col gap-1.5 py-3" data-testid="agent-info-connection-note">
      <span className="text-[10px] font-medium uppercase tracking-wider text-muted-foreground/70">
        Model connection
      </span>
      <span className="text-sm text-muted-foreground">{note}</span>
    </div>
  );
}
