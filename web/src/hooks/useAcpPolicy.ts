import { useQuery } from "@tanstack/react-query";
import { authenticatedFetch } from "@/lib/identity";

/** Read-only state from ``GET /v1/acp-policy`` (admin). */
export interface AcpPolicyState {
  /** The ``acp_policy_all_tools`` release feature. */
  enabled: boolean;
  /** Whether every Copilot CLI tool call goes to policies (feature on and config key true). */
  effective: boolean;
  /** ``server`` when ``acp_policy.all_tools`` is set; ``hosts`` when each host's flag decides. */
  source?: "server" | "hosts";
}

async function fetchAcpPolicy(): Promise<AcpPolicyState> {
  const res = await authenticatedFetch("/v1/acp-policy");
  if (!res.ok) throw new Error(`${res.status} ${res.statusText}`);
  return (await res.json()) as AcpPolicyState;
}

/** Fetch the server's Copilot CLI policy-coverage setting (admin only). */
export function useAcpPolicy({ enabled = true }: { enabled?: boolean } = {}) {
  return useQuery({
    queryKey: ["acp-policy"],
    queryFn: fetchAcpPolicy,
    staleTime: 5_000,
    enabled,
  });
}
