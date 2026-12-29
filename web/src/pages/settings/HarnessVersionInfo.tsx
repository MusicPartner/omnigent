import type { MouseEvent } from "react";
import { ArrowUpCircleIcon, CheckIcon, RefreshCwIcon, TriangleAlertIcon } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import type { HarnessVersions } from "@/hooks/useHarnessReport";
import { cn } from "@/lib/utils";
import {
  formatCheckedTime,
  harnessVersionStatus,
  type HarnessVersionRight,
  type HarnessVersionView,
} from "@/lib/harnessReport";
import {
  HARNESS_UPDATE_CHECK_ENTRY,
  type HarnessVersionEntry,
} from "./search/catalog/forkSettings";
import { settingsControlProps } from "./search/settingsControl";
import { SettingsItem } from "./search/SettingsItem";

/** Colour per tone. Success is the same green the harness card's "Configured" uses. */
const TONE_CLASS: Record<HarnessVersionRight["tone"], string> = {
  success: "text-green-600 dark:text-green-400",
  warning: "border-amber-500/30 bg-amber-500/10 text-amber-700 dark:text-amber-300",
  info: "border-info/30 bg-info/10 text-info",
  muted: "text-muted-foreground",
};

/** The command that updates a program Omnigent cannot update, by harness. */
const UPDATE_COMMANDS: Partial<Record<string, string>> = { "acp:copilot-cli": "copilot update" };

/**
 * Header control after the Machine selector: runs the latest-version check for the
 * selected host and states what is known. The text and the control keep their size
 * in every state, so the header does not reflow.
 */
export function HarnessVersionCheck({ versions }: { versions: HarnessVersions }) {
  // After a failed request the warning line is this entry's row, with its own "Try again".
  if (!versions.enabled || versions.hidden || versions.retry) return null;
  const checkProps = settingsControlProps(
    HARNESS_UPDATE_CHECK_ENTRY,
    "check",
    versions.checking ? { alternative: "checking" } : undefined,
  );
  const label = checkProps["aria-label"];
  const stateText = versions.checking
    ? "Checking…"
    : versions.checkedAt !== null
      ? `Checked ${formatCheckedTime(versions.checkedAt)}`
      : "Not checked for updates";
  return (
    <SettingsItem entry={HARNESS_UPDATE_CHECK_ENTRY} className="flex items-center gap-2">
      <Tooltip>
        <TooltipTrigger asChild>
          <Button
            {...checkProps}
            variant="ghost"
            size="sm"
            className="h-8 px-2"
            disabled={versions.checking}
            onClick={versions.checkForUpdates}
          >
            <RefreshCwIcon
              className={cn("size-3.5", versions.checking && "animate-spin")}
              aria-hidden
            />
            <span className="hidden @[520px]:inline">{label}</span>
          </Button>
        </TooltipTrigger>
        <TooltipContent>{label}</TooltipContent>
      </Tooltip>
      {/* Fixed width sized for the longest state, so the buttons beside it never move. A
          narrow page has no room for it; a screen reader still gets it. */}
      <span className="sr-only text-right text-xs whitespace-nowrap text-muted-foreground @[520px]:not-sr-only @[520px]:min-w-44">
        {stateText}
      </span>
    </SettingsItem>
  );
}

/** Muted line below the search row, shown when a load or check could not finish. */
export function HarnessVersionWarning({ versions }: { versions: HarnessVersions }) {
  if (!versions.enabled || versions.hidden || versions.checkWarning === null) return null;
  const line = (
    <p role="status" className="flex items-center gap-1.5 text-xs text-muted-foreground">
      <TriangleAlertIcon className="size-3.5 shrink-0" aria-hidden />
      {versions.checkWarning}
      {versions.retry && (
        <Button
          variant="link"
          size="xs"
          className="h-auto p-0"
          {...settingsControlProps(HARNESS_UPDATE_CHECK_ENTRY, "retry")}
          onClick={versions.retry}
        >
          Try again
        </Button>
      )}
    </p>
  );
  const spacing = "-mt-4 mb-6";
  if (!versions.retry) return <div className={spacing}>{line}</div>;
  return (
    <SettingsItem entry={HARNESS_UPDATE_CHECK_ENTRY} className={spacing}>
      {line}
    </SettingsItem>
  );
}

/**
 * Footer row at the bottom of an installed harness's card. It always shows exactly
 * one status on the right, and the installed version on the left with a tooltip.
 * The row wraps rather than overflowing. Renders nothing for an uninstalled harness.
 */
export function HarnessVersionFooter({
  version,
  entry,
  statusless,
}: {
  version: HarnessVersionView;
  entry: HarnessVersionEntry;
  /** The card says what is wrong itself, so the version has no status of its own. */
  statusless?: boolean;
}) {
  const { row } = version;
  const status = harnessVersionStatus(row);
  const hasNotice = version.busy !== null || version.failure !== null;
  // The card's status then says that the version is unread.
  const unreadSaid = statusless && row.installed_version === null;
  if (status === null || (unreadSaid && !row.can_update && !hasNotice)) return null;
  return (
    <SettingsItem entry={entry} className="mt-auto flex min-w-0 flex-col gap-2 text-xs">
      {/* At least the Update button's height, so a pill row and a text row are the same height. */}
      <div className="flex min-h-6 min-w-0 flex-wrap items-center gap-x-2 gap-y-1">
        {!unreadSaid && (
          <Tooltip>
            <TooltipTrigger asChild>
              <span
                {...settingsControlProps(entry, "installed", {
                  runtime: row.installed_version ?? "version unknown",
                })}
                tabIndex={0}
                className="min-w-0 truncate tabular-nums text-muted-foreground"
              >
                {status.installed}
              </span>
            </TooltipTrigger>
            <TooltipContent>{status.tooltip}</TooltipContent>
          </Tooltip>
        )}
        <div className="ml-auto flex min-w-0 max-w-full flex-wrap items-center justify-end gap-1.5">
          {!statusless && (
            <RightStatus
              right={status.right}
              entry={entry}
              name={
                status.state === "newer"
                  ? { runtime: row.latest_version ?? "", variant: "newer" }
                  : { runtime: row.minimum_version !== null ? `${row.minimum_version}+` : "update" }
              }
            />
          )}
          {status.state === "newer" && !row.can_update && (
            <span className="text-muted-foreground">
              {UPDATE_COMMANDS[row.harness] !== undefined
                ? `Run "${UPDATE_COMMANDS[row.harness]}" on this host`
                : "Update manually on this host"}
            </span>
          )}
          {row.can_update ? (
            <Tooltip>
              <TooltipTrigger asChild>
                <Button
                  size="xs"
                  variant="outline"
                  className="shrink-0 px-1.5 @[520px]:px-2"
                  {...settingsControlProps(entry, "update", {
                    runtime: row.display,
                    variant: version.updating ? "updating" : undefined,
                  })}
                  disabled={version.updating}
                  onClick={runWithoutFollowingLink(version.onUpdate)}
                >
                  <ArrowUpCircleIcon className="size-3.5" aria-hidden />
                  <span className="hidden @[520px]:inline">
                    {version.updating ? "Updating…" : "Update"}
                  </span>
                </Button>
              </TooltipTrigger>
              <TooltipContent>{`Update ${row.display}`}</TooltipContent>
            </Tooltip>
          ) : null}
        </div>
      </div>
      {hasNotice ? <HarnessVersionNotice version={version} entry={entry} /> : null}
    </SettingsItem>
  );
}

/** The right-hand status: a pill for attention states, plain text with an icon otherwise. */
function RightStatus({
  right,
  entry,
  name,
}: {
  right: HarnessVersionRight;
  entry: HarnessVersionEntry;
  /** What a pill's text says around the version, as the entry's name template has it. */
  name: { runtime: string; variant?: "newer" };
}) {
  const icon =
    right.icon === "check" ? (
      <CheckIcon className="size-3 shrink-0" aria-hidden />
    ) : right.icon === "warning" ? (
      <TriangleAlertIcon className="size-3 shrink-0" aria-hidden />
    ) : null;
  if (right.pill) {
    return (
      <Badge
        {...settingsControlProps(entry, "status", { ...name, runtime: name.runtime })}
        variant="outline"
        tabIndex={0}
        className={cn("min-w-0 max-w-full shrink gap-1 text-xs", TONE_CLASS[right.tone])}
      >
        {icon}
        <span className="truncate">{right.text}</span>
      </Badge>
    );
  }
  return (
    <span className={cn("inline-flex min-w-0 items-center gap-1", TONE_CLASS[right.tone])}>
      {icon}
      <span className="truncate">{right.text}</span>
    </span>
  );
}

/** Shown in the footer only after a refused update or a failed one. */
function HarnessVersionNotice({
  version,
  entry,
}: {
  version: HarnessVersionView;
  entry: HarnessVersionEntry;
}) {
  return (
    <div className="flex min-w-0 flex-wrap items-center gap-2">
      {version.busy !== null ? (
        <span role="alert" className="flex flex-wrap items-center gap-2 text-muted-foreground">
          {sessionsRunningCopy(version.busy.runningSessions)}
          <Button
            {...settingsControlProps(entry, "updateAnyway")}
            size="xs"
            variant="outline"
            onClick={runWithoutFollowingLink(version.onUpdateAnyway)}
          >
            Update anyway
          </Button>
        </span>
      ) : null}
      {version.failure !== null ? (
        // The failure can hold a long path or word, which must not widen the card.
        <span role="alert" className="min-w-0 text-destructive [overflow-wrap:anywhere]">
          Couldn't update {version.row.display}: {version.failure}
        </span>
      ) : null}
    </div>
  );
}

/** The card's link would open the harness page; the version actions must not. */
function runWithoutFollowingLink(action: () => void) {
  return (event: MouseEvent) => {
    event.preventDefault();
    event.stopPropagation();
    action();
  };
}

function sessionsRunningCopy(runningSessions: number | null): string {
  if (runningSessions === null) return "Sessions are running on this host.";
  return `${runningSessions} ${runningSessions === 1 ? "session is" : "sessions are"} running on this host.`;
}
