// Query hooks for project connections and managed connections (the `project_connections`
// release flag). The flag hook gates every surface; the rest are plain react-query hooks.

import { type QueryClient, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { withoutConnections } from "@/components/connections/useProjectSettingsConnections";
import { useServerInfo } from "@/lib/CapabilitiesContext";
import {
  readProjectLaunchDefaults,
  writeProjectLaunchDefaults,
} from "@/lib/projectLaunchPreferences";
import { isFeatureEnabled, isSingleUserMode } from "@/lib/capabilities";
import {
  type ConnectionFamily,
  type ManagedConnection,
  type ModelTestApi,
  type ManagedConnectionCreate,
  type ManagedConnectionPatch,
  type ProjectConnectionBody,
  clearProjectConnection,
  createManagedConnection,
  deleteManagedConnection,
  discoverManagedConnectionModels,
  listManagedConnections,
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
export function useManagedConnections(enabled = true, client?: QueryClient) {
  return useQuery<ManagedConnection[] | null>(
    {
      queryKey: MANAGED_CONNECTIONS_KEY,
      queryFn: listManagedConnections,
      enabled,
      staleTime: 30_000,
    },
    client,
  );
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

/** List what a saved connection's gateway serves (an explicit, read-only action). */
export function useDiscoverModels() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (id: string) => discoverManagedConnectionModels(id),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: MANAGED_CONNECTIONS_KEY }),
  });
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
    const key = ["project-config", project.id];
    const before = queryClient.getQueryData<ProjectConfig>(key);
    const after = project.config ?? {};
    // New Chat forgets the last start once the settings change; a connection is not one.
    if (before && withoutConnections(before) === withoutConnections(after)) {
      const launch = readProjectLaunchDefaults(project.id, before);
      if (launch) writeProjectLaunchDefaults(project.id, launch, after);
    }
    queryClient.setQueryData<ProjectConfig>(key, after);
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
