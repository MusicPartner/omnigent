// Query hooks for project connections and managed connections (the `project_connections`
// release flag). The flag hook gates every surface; the rest are plain react-query hooks.

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useServerInfo } from "@/lib/CapabilitiesContext";
import { isFeatureEnabled, isSingleUserMode } from "@/lib/capabilities";
import {
  type ConnectionFamily,
  type ManagedConnection,
  type ModelTestApi,
  type PassthroughKey,
  type ManagedConnectionCreate,
  type ManagedConnectionPatch,
  type ProjectConnectionBody,
  clearProjectConnection,
  createManagedConnection,
  deleteManagedConnection,
  deletePassthroughKey,
  discoverManagedConnectionModels,
  listManagedConnections,
  listPassthroughKeys,
  setPassthroughKey,
  setProjectConnection,
  testManagedConnectionModel,
  updateManagedConnection,
} from "@/lib/connectionsApi";
import type { Project, ProjectConfig } from "@/lib/projectsApi";
import { useIsAdmin } from "./useIsAdmin";

export const MANAGED_CONNECTIONS_KEY = ["managed-connections"] as const;

/** Whether the connections UI is on: the `project_connections` release flag. */
export function useConnectionsEnabled(): boolean {
  return isFeatureEnabled(useServerInfo(), "project_connections");
}

/** Whether the viewer may create and change shared connections (admins; everyone when single-user). */
export function useCanManageShared(): boolean {
  const info = useServerInfo();
  const isAdmin = useIsAdmin();
  return isAdmin || isSingleUserMode(info);
}

/** The viewer's managed connections; `null` if none are offered, `undefined` while loading. */
export function useManagedConnections(enabled = true) {
  return useQuery<ManagedConnection[] | null>({
    queryKey: MANAGED_CONNECTIONS_KEY,
    queryFn: listManagedConnections,
    enabled,
    staleTime: 30_000,
  });
}

export function useCreateManagedConnection() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (body: ManagedConnectionCreate) => createManagedConnection(body),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: MANAGED_CONNECTIONS_KEY }),
  });
}

export function useUpdateManagedConnection() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ id, body }: { id: string; body: ManagedConnectionPatch }) =>
      updateManagedConnection(id, body),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: MANAGED_CONNECTIONS_KEY }),
  });
}

export function useDeleteManagedConnection() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (id: string) => deleteManagedConnection(id),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: MANAGED_CONNECTIONS_KEY }),
  });
}

export const PASSTHROUGH_KEYS_KEY = ["connection-passthrough-keys"] as const;

/** The viewer's own passthrough keys, one per Archestra gateway. */
export function usePassthroughKeys(enabled = true) {
  return useQuery<PassthroughKey[]>({
    queryKey: PASSTHROUGH_KEYS_KEY,
    queryFn: listPassthroughKeys,
    enabled,
    staleTime: 30_000,
  });
}

export function useSetPassthroughKey() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ gatewayUrl, key }: { gatewayUrl: string; key: string }) =>
      setPassthroughKey(gatewayUrl, key),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: PASSTHROUGH_KEYS_KEY }),
  });
}

export function useDeletePassthroughKey() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (id: string) => deletePassthroughKey(id),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: PASSTHROUGH_KEYS_KEY }),
  });
}

/** List what a saved connection's gateway serves (an explicit, read-only action). */
export function useDiscoverModels() {
  return useMutation({ mutationFn: (id: string) => discoverManagedConnectionModels(id) });
}

/** Send one test prompt to one model (an explicit, confirmed action that may cost tokens). */
export function useTestModel() {
  return useMutation({
    mutationFn: ({ id, model, api }: { id: string; model: string; api: ModelTestApi }) =>
      testManagedConnectionModel(id, model, api),
  });
}

/** Seed a project's fresh config into the caches the project settings read. */
function useSeedProject() {
  const queryClient = useQueryClient();
  return (project: Project) => {
    queryClient.setQueryData<ProjectConfig>(["project-config", project.id], project.config ?? {});
  };
}

/** Bind (`body`) or clear (`null`) a project's connection for one harness family. */
export function useChangeProjectConnection() {
  const seed = useSeedProject();
  return useMutation({
    mutationFn: ({
      projectId,
      family,
      body,
    }: {
      projectId: string;
      family: ConnectionFamily;
      body: ProjectConnectionBody | null;
    }) =>
      body === null
        ? clearProjectConnection(projectId, family)
        : setProjectConnection(projectId, family, body),
    onSuccess: seed,
  });
}
