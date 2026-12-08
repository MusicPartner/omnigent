import { SettingsGroup } from "@/components/SettingsGroup";
import { useAzureDevOpsServer } from "@/hooks/useAzureDevOpsServer";

/** Read-only Admin section: configured Azure DevOps Server hosts. Hidden while the feature is off. */
export function AzureDevOpsServerSettings() {
  const { data } = useAzureDevOpsServer();
  if (!data?.enabled) return null;
  return (
    <SettingsGroup title="Azure DevOps Server" testId="settings-group-azure-devops-server">
      <p className="text-sm text-muted-foreground">
        <span className="font-medium text-foreground">Enabled</span>. Turn the feature off with{" "}
        <code>OMNIGENT_FEATURES=-azure_devops_server</code> in the server environment. Hosts come
        from <code>azure_devops.server_hosts</code> in the server config or the server environment,
        and are sent to connected hosts when a runner starts.
      </p>
      <h3 className="mt-4 text-ui font-medium">Configured hosts</h3>
      {data.hosts.length === 0 ? (
        <p className="mt-1 text-sm text-muted-foreground">
          No Azure DevOps Server hosts configured.
        </p>
      ) : (
        <ul className="mt-1 flex flex-col gap-1 text-sm" data-testid="azure-devops-server-hosts">
          {data.hosts.map((host) => (
            <li key={`${host.authority}/${host.prefix}`}>
              <span className="font-mono">
                {host.authority}
                {host.prefix ? `/${host.prefix}` : ""}
              </span>
              <span className="ml-2 text-muted-foreground">
                API {host.api_version ?? "default"}
              </span>
            </li>
          ))}
        </ul>
      )}
      <h3 className="mt-4 text-ui font-medium">Connected hosts</h3>
      {data.connected_hosts.length === 0 ? (
        <p className="mt-1 text-sm text-muted-foreground">No hosts connected.</p>
      ) : (
        <ul
          className="mt-1 flex flex-col gap-1 text-sm"
          data-testid="azure-devops-server-connected"
        >
          {data.connected_hosts.map((host) => (
            <li key={host.host_id} className="flex gap-2">
              <span>{host.name || host.host_id}</span>
              <span className="text-muted-foreground">
                {host.recognizes ? "Applies the server's hosts" : "Needs its own host setting"}
              </span>
            </li>
          ))}
        </ul>
      )}
    </SettingsGroup>
  );
}
