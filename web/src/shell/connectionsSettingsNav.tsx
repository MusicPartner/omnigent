// The Settings › Model connections page (`/settings/connections`) for the `project_connections`
// release flag. It sits outside `SettingsSectionId` on purpose: upstream's search and audit
// enumerate every id in that union. The page's rows are searchable through the fork catalog.

import { PlugZapIcon } from "lucide-react";
import { Fragment, type ReactNode } from "react";
import { Button } from "@/components/ui/button";
import { useConnectionsEnabled } from "@/hooks/useConnections";
import { Link, useLocation } from "@/lib/routing";
import { cn } from "@/lib/utils";
import { SIDEBAR_ROW } from "./sidebarStyles";

const CONNECTIONS_PATH = "/settings/connections";

/** Shape of a settings nav group; the nav's own group type is not exported. */
interface NavGroupLike {
  items: readonly { id: string }[];
}

/** Whether the URL is the Model connections page and the release flag is on. */
export function useIsConnectionsRoute(): boolean {
  const enabled = useConnectionsEnabled();
  const segments = useLocation().pathname.split("/").filter(Boolean);
  const idx = segments.lastIndexOf("settings");
  return enabled && idx !== -1 && segments[idx + 1] === "connections";
}

/** A nav row, followed by the Model connections row where it belongs. */
export function withConnectionsNav(row: ReactNode, slot: Parameters<typeof ConnectionsNavSlot>[0]) {
  return (
    <Fragment key={slot.itemId}>
      {row}
      <ConnectionsNavSlot {...slot} />
    </Fragment>
  );
}

/** Model connections follows the Harnesses row, or closes the first group when Harnesses is absent. */
export function ConnectionsNavSlot({
  itemId,
  group,
  groups,
  onNavClick,
}: {
  /** Set for the row rendered after an item; omitted for the row after a group. */
  itemId?: string;
  group?: NavGroupLike;
  groups: readonly NavGroupLike[];
  onNavClick: (e: React.MouseEvent<HTMLAnchorElement>) => void;
}) {
  const hasHarnessesItem = groups.some((g) => g.items.some((i) => i.id === "harnesses"));
  const follows =
    itemId !== undefined ? itemId === "harnesses" : !hasHarnessesItem && group === groups[0];
  return follows ? <ConnectionsNavLink onNavClick={onNavClick} /> : null;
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
