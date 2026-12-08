import { useQuery } from "@tanstack/react-query";
import { authenticatedFetch } from "@/lib/identity";

/** One configured Azure DevOps Server host: authority, virtual directory, REST version. */
export interface AzureDevOpsServerHost {
  authority: string;
  prefix: string;
  api_version: string | null;
}

/** A connected host and whether it applies the server's list to its runners. */
export interface AzureDevOpsServerConnectedHost {
  host_id: string;
  name: string;
  recognizes: boolean;
}

/** Read-only state from ``GET /v1/azure-devops-server`` (admin). */
export interface AzureDevOpsServerState {
  enabled: boolean;
  hosts: AzureDevOpsServerHost[];
  connected_hosts: AzureDevOpsServerConnectedHost[];
}

async function fetchAzureDevOpsServer(): Promise<AzureDevOpsServerState> {
  const res = await authenticatedFetch("/v1/azure-devops-server");
  if (!res.ok) throw new Error(`${res.status} ${res.statusText}`);
  return (await res.json()) as AzureDevOpsServerState;
}

/** Fetch the server's Azure DevOps Server host configuration (admin only). */
export function useAzureDevOpsServer({ enabled = true }: { enabled?: boolean } = {}) {
  return useQuery({
    queryKey: ["azure-devops-server"],
    queryFn: fetchAzureDevOpsServer,
    staleTime: 5_000,
    enabled,
  });
}
