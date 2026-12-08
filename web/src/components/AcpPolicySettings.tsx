import { SettingsGroup } from "@/components/SettingsGroup";
import { useAcpPolicy } from "@/hooks/useAcpPolicy";

/** Read-only Admin section: Copilot CLI policy coverage. Hidden while the feature is off. */
export function AcpPolicySettings() {
  const { data } = useAcpPolicy();
  if (!data?.enabled) return null;
  return (
    <SettingsGroup title="Copilot CLI policies" testId="settings-group-acp-policy">
      <p className="text-sm text-muted-foreground">
        Every Copilot CLI tool call reaches tool-call policies:{" "}
        <span className="font-medium text-foreground" data-testid="acp-policy-effective">
          {data.effective ? "on" : "off"}
        </span>
        . Set <code>policies.acp_all_tools</code> in the server config; hosts cannot change it.
      </p>
    </SettingsGroup>
  );
}
