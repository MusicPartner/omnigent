// The Settings › Model connections page (`/settings/connections`) for the `project_connections`
// release flag. It sits outside `SettingsSectionId` on purpose: the settings search and its
// audit enumerate every id in that union, and this page has no searchable rows.

import { PlugZapIcon } from "lucide-react";
import { Button } from "@/components/ui/button";
import { useConnectionsEnabled } from "@/hooks/useConnections";
import { Link, useLocation } from "@/lib/routing";
import { cn } from "@/lib/utils";
import { SIDEBAR_ROW } from "./sidebarStyles";

const CONNECTIONS_PATH = "/settings/connections";

/** Whether the URL is the Model connections page and the release flag is on. */
export function useIsConnectionsRoute(): boolean {
  const enabled = useConnectionsEnabled();
  const segments = useLocation().pathname.split("/").filter(Boolean);
  const idx = segments.lastIndexOf("settings");
  return enabled && idx !== -1 && segments[idx + 1] === "connections";
}

/** The sidebar row for the Model connections page; nothing while the release flag is off. */
export function ConnectionsNavLink({
  onNavClick,
}: {
  onNavClick: (e: React.MouseEvent<HTMLAnchorElement>) => void;
}) {
  const enabled = useConnectionsEnabled();
  const selected = useIsConnectionsRoute();
  if (!enabled) return null;
  return (
    <Button
      asChild
      variant="ghost"
      className={cn(
        SIDEBAR_ROW,
        "w-full justify-start border-0 font-normal",
        selected &&
          "bg-[var(--sidebar-active)] text-[var(--sidebar-active-foreground)] hover:bg-[var(--sidebar-active)] hover:text-[var(--sidebar-active-foreground)] dark:hover:bg-[var(--sidebar-active)] dark:hover:text-[var(--sidebar-active-foreground)]",
      )}
    >
      <Link
        to={CONNECTIONS_PATH}
        onClick={onNavClick}
        data-testid="settings-nav-connections"
        componentId="settings.nav.connections"
        aria-current={selected ? "page" : undefined}
      >
        <PlugZapIcon className="ui-icon text-muted-foreground" />
        Model connections
      </Link>
    </Button>
  );
}
