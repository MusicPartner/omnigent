// The project settings dialog's connection drafts, one per harness family. The dialog's Save
// writes them (after the project config) through `saveAll`; nothing saves on its own.

import { useEffect, useState } from "react";
import { toast } from "sonner";
import { useChangeProjectConnection } from "@/hooks/useConnections";
import { CONNECTION_FAMILIES, type ConnectionFamily, sessionsNotice } from "@/lib/connectionsApi";
import {
  type ProjectConnectionDraft,
  buildProjectConnectionBody,
  draftFromProjectConnection,
  projectConnectionProblem,
  readProjectConnection,
} from "@/lib/connectionsForm";

type FamilyDrafts = Record<ConnectionFamily, ProjectConnectionDraft>;

function storedDrafts(config: object | undefined): FamilyDrafts {
  const drafts = {} as FamilyDrafts;
  for (const family of CONNECTION_FAMILIES) {
    drafts[family] = draftFromProjectConnection(readProjectConnection(config, family));
  }
  return drafts;
}

export interface ProjectConnectionDrafts {
  drafts: FamilyDrafts;
  setDraft: (family: ConnectionFamily, patch: Partial<ProjectConnectionDraft>) => void;
  /** Per family, why its edited draft cannot be saved; `null` when it can. */
  problems: Record<ConnectionFamily, string | null>;
  /** The first problem across the families, or `null`. */
  problem: string | null;
  /** The managed connections picked now, in a project config's shape. */
  drafted: object;
  /** Whether a draft differs from its stored binding. */
  edited: boolean;
  /** Writes every family whose draft differs from its stored binding. */
  saveAll: () => Promise<void>;
}

/** Drafts follow the project's stored config; changing `resetKey` (dialog opens) drops edits. */
export function useProjectConnectionDrafts(
  projectId: string | null,
  config: object | undefined,
  resetKey: unknown,
): ProjectConnectionDrafts {
  const change = useChangeProjectConnection();
  const [drafts, setDrafts] = useState(() => storedDrafts(config));
  const storedKey = JSON.stringify(
    CONNECTION_FAMILIES.map((family) => readProjectConnection(config, family)),
  );
  useEffect(() => {
    setDrafts(storedDrafts(config));
    // `storedKey` stands for the bindings in `config`, which changes identity too often.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [storedKey, resetKey]);

  const stored = storedDrafts(config);
  const edited = (family: ConnectionFamily) =>
    drafts[family].choice !== "native" &&
    JSON.stringify(drafts[family]) !== JSON.stringify(stored[family]);
  const problems = {} as Record<ConnectionFamily, string | null>;
  for (const family of CONNECTION_FAMILIES) {
    problems[family] = edited(family) ? projectConnectionProblem(drafts[family]) : null;
  }

  const saveAll = async () => {
    if (projectId === null) return;
    // One at a time: both families write the same project config.
    for (const family of CONNECTION_FAMILIES) {
      if (!edited(family)) continue;
      const draft = drafts[family];
      // oxlint-disable-next-line no-await-in-loop -- Sequential writes.
      const changed = await change.mutateAsync({
        projectId,
        family,
        body: draft.choice === "none" ? null : buildProjectConnectionBody(draft),
      });
      const notice = sessionsNotice(changed.connection_sessions);
      if (notice) toast.info(`Connection removed from the project. ${notice}`);
    }
  };

  return {
    drafts,
    setDraft: (family, patch) =>
      setDrafts((prev) => ({ ...prev, [family]: { ...prev[family], ...patch } })),
    drafted: {
      connections: Object.fromEntries(
        CONNECTION_FAMILIES.filter((family) => drafts[family].choice === "managed").map(
          (family) => [family, buildProjectConnectionBody(drafts[family])],
        ),
      ),
    },
    edited: CONNECTION_FAMILIES.some(edited),
    problems,
    problem: CONNECTION_FAMILIES.map((family) => problems[family]).find(Boolean) ?? null,
    saveAll,
  };
}
