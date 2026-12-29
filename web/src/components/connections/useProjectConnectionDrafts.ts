// The drafts of a project's connections, one per harness family, written by `saveAll`.

import { useEffect, useRef, useState } from "react";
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
  /** Whether a draft differs from its stored binding. */
  edited: boolean;
  /** Whether a write is running. */
  saving: boolean;
  /** Writes every family whose draft differs from its stored binding. */
  saveAll: () => Promise<void>;
}

/** Drafts follow each family's stored binding when it changes; another project drops edits. */
export function useProjectConnectionDrafts(
  projectId: string | null,
  config: object | undefined,
): ProjectConnectionDrafts {
  const change = useChangeProjectConnection();
  const [drafts, setDrafts] = useState(() => storedDrafts(config));
  const storedKey = JSON.stringify(
    CONNECTION_FAMILIES.map((family) => readProjectConnection(config, family)),
  );
  const followed = useRef({ projectId, stored: drafts });
  useEffect(() => {
    const next = storedDrafts(config);
    const previous = followed.current;
    followed.current = { projectId, stored: next };
    setDrafts((current) => {
      if (previous.projectId !== projectId) return next;
      // A half-failed save or another tab changes one family; the other choices stay.
      const result = { ...current };
      for (const family of CONNECTION_FAMILIES) {
        if (JSON.stringify(previous.stored[family]) !== JSON.stringify(next[family])) {
          result[family] = next[family];
        }
      }
      return result;
    });
    // `storedKey` stands for the bindings in `config`, which changes identity too often.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [storedKey, projectId]);

  const stored = storedDrafts(config);
  const edited = (family: ConnectionFamily) =>
    drafts[family].choice !== "native" &&
    // "None" over no binding is nothing to save, whatever the hidden fields hold.
    !(drafts[family].choice === "none" && stored[family].choice === "none") &&
    JSON.stringify(drafts[family]) !== JSON.stringify(stored[family]);
  const problems = {} as Record<ConnectionFamily, string | null>;
  for (const family of CONNECTION_FAMILIES) {
    problems[family] = edited(family) ? projectConnectionProblem(drafts[family]) : null;
  }

  // Held across both writes, so nothing else saves between them.
  const [saving, setSaving] = useState(false);
  const saveAll = async () => {
    if (projectId === null) return;
    setSaving(true);
    try {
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
      toast.success("Connections saved.");
    } finally {
      setSaving(false);
    }
  };

  return {
    drafts,
    setDraft: (family, patch) =>
      setDrafts((prev) => ({ ...prev, [family]: { ...prev[family], ...patch } })),
    edited: CONNECTION_FAMILIES.some(edited),
    saving,
    problems,
    problem: CONNECTION_FAMILIES.map((family) => problems[family]).find(Boolean) ?? null,
    saveAll,
  };
}
