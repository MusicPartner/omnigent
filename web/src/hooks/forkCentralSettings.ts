import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  CENTRAL_SETTINGS_PATH,
  centralSettingErrorMessage,
  centralSettingHostsPath,
  withSavedCentralSetting,
  type CentralSetting,
  type CentralSettingHostPage,
  type CentralSettingHostQuery,
  type CentralSettingUpdate,
} from "@/lib/forkCentralSettings";
import { authenticatedFetch } from "@/lib/identity";
import { useServerInfo } from "@/lib/CapabilitiesContext";
import { isFeatureEnabled } from "@/lib/capabilities";

export function useCentralSettingsOn() {
  return isFeatureEnabled(useServerInfo(), "central_settings");
}

const CENTRAL_SETTINGS_QUERY_KEY = ["central-settings"];

async function fetchCentralSettings(): Promise<CentralSetting[]> {
  const res = await authenticatedFetch(CENTRAL_SETTINGS_PATH);
  if (!res.ok) throw new Error(`${res.status} ${res.statusText}`);
  const body = (await res.json()) as { settings: CentralSetting[] };
  return body.settings;
}

/** The central settings this server offers (admin only). */
export function useCentralSettings({ enabled = true }: { enabled?: boolean } = {}) {
  return useQuery({
    queryKey: CENTRAL_SETTINGS_QUERY_KEY,
    queryFn: fetchCentralSettings,
    staleTime: 5_000,
    enabled,
  });
}

async function fetchCentralSettingHosts(
  query: CentralSettingHostQuery,
): Promise<CentralSettingHostPage> {
  const res = await authenticatedFetch(centralSettingHostsPath(query));
  if (!res.ok) throw new Error(`${res.status} ${res.statusText}`);
  return (await res.json()) as CentralSettingHostPage;
}

/** One page of a setting's full host list, filtered by status and name (admin only). */
export function useCentralSettingHosts(
  query: CentralSettingHostQuery,
  { enabled = true }: { enabled?: boolean } = {},
) {
  return useQuery({
    queryKey: ["central-settings", "hosts", query],
    queryFn: () => fetchCentralSettingHosts(query),
    placeholderData: keepPreviousData,
    enabled,
  });
}

/** `PUT /v1/central-settings/{name}`. On success the server's setting replaces the cached one. */
export function useSaveCentralSetting() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async ({
      name,
      update,
    }: {
      name: string;
      update: CentralSettingUpdate;
    }): Promise<CentralSetting> => {
      const res = await authenticatedFetch(`/v1/central-settings/${encodeURIComponent(name)}`, {
        method: "PUT",
        retryRateLimited: true,
        // A newer save of the same setting supersedes a retry still waiting out a 429.
        replaces: `central-setting:${name}`,
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(update),
      });
      if (!res.ok) {
        const body: unknown = await res.json().catch(() => null);
        throw new Error(centralSettingErrorMessage(res.status, body));
      }
      return (await res.json()) as CentralSetting;
    },
    onSuccess: (saved) => {
      queryClient.setQueryData<CentralSetting[]>(CENTRAL_SETTINGS_QUERY_KEY, (current) =>
        current ? withSavedCentralSetting(current, saved) : current,
      );
    },
  });
}
