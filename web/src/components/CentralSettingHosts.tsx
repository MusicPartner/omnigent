import { Fragment, useState } from "react";
import { CheckIcon, TriangleAlertIcon } from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { useCentralSettingHosts } from "@/hooks/forkCentralSettings";
import {
  CENTRAL_SETTING_HOST_FILTER_LABELS,
  CENTRAL_SETTING_HOST_PAGE_SIZE,
  CENTRAL_SETTING_HOST_SEARCH_LIMIT,
  CENTRAL_SETTING_INLINE_HOST_LIMIT,
  centralSettingGroupReasonText,
  centralSettingHostFilterCount,
  centralSettingHostLabel,
  centralSettingHostNameParts,
  centralSettingHostNameSeparator,
  centralSettingHostRangeText,
  centralSettingHostSummaryText,
  centralSettingReasonText,
  centralSettingTimingText,
  groupCentralSettingHostsByReason,
  type CentralSetting,
  type CentralSettingHost,
  type CentralSettingHostFilter,
  type CentralSettingHostGroup,
} from "@/lib/forkCentralSettings";
import type { CentralSettingEntry } from "@/pages/settings/search/catalog/forkSettings";
import { settingsControlProps } from "@/pages/settings/search/settingsControl";
import { settingsOverlayProps } from "@/pages/settings/search/settingsOwnership";

const FILTERS: CentralSettingHostFilter[] = ["all", "applies", "unsupported"];

/** The warning tone of the "Cannot apply" pill, reused for the failure lines. */
const WARNING_TEXT_CLASS = "text-[#8f5c0a] dark:text-warning";

/** One failure line: the hosts that cannot apply first, then why. A host name never breaks. */
function HostGroupLine({ group }: { group: CentralSettingHostGroup }) {
  const { shown, more } = centralSettingHostNameParts(group.hosts);
  return (
    <li className={`flex items-start gap-1.5 ${WARNING_TEXT_CLASS}`}>
      <TriangleAlertIcon aria-hidden className="mt-0.5 size-3.5 shrink-0" />
      <span>
        {shown.map((host, index) => (
          <Fragment key={host.host_id}>
            {centralSettingHostNameSeparator(index, shown.length, more)}
            <span className="whitespace-nowrap">{centralSettingHostLabel(host)}</span>
          </Fragment>
        ))}
        {more > 0 && ` and ${more} more`}: {centralSettingGroupReasonText(group)}
      </span>
    </li>
  );
}

/**
 * Under a setting: how many hosts apply it and when, the hosts that cannot, grouped by reason, and
 * for more than a few hosts a dialog that pages through every one. Hosts that cannot apply are
 * fetched in one page, so the inline part stays the same size however many hosts connect.
 */
export function CentralSettingHostSummary({
  setting,
  entry,
}: {
  setting: CentralSetting;
  entry: CentralSettingEntry;
}) {
  const [open, setOpen] = useState(false);
  const summary = setting.host_summary;
  const listed = useCentralSettingHosts(
    {
      name: setting.name,
      status: "unsupported",
      query: "",
      offset: 0,
      limit: CENTRAL_SETTING_HOST_PAGE_SIZE,
    },
    { enabled: summary.unsupported > 0 },
  );
  const label = `${setting.title} hosts`;
  const hostsLoaded = listed.data !== undefined;
  const hosts = listed.data?.hosts ?? [];
  const groups = groupCentralSettingHostsByReason(hosts);
  const unsupportedListed = groups.reduce((count, group) => count + group.hosts.length, 0);
  const remaining = hostsLoaded ? summary.unsupported - unsupportedListed : 0;
  return (
    <section aria-label={label} className="flex flex-col gap-2 text-sm">
      <p className="text-muted-foreground">
        {centralSettingHostSummaryText(summary)} · {centralSettingTimingText(setting)}
      </p>
      {groups.length > 0 && (
        <ul className="flex flex-col gap-1">
          {groups.map((group) => (
            <HostGroupLine key={group.reason} group={group} />
          ))}
        </ul>
      )}
      {remaining > 0 && (
        <p className="text-xs text-muted-foreground">and {remaining} more cannot apply</p>
      )}
      {summary.total > CENTRAL_SETTING_INLINE_HOST_LIMIT && (
        <div>
          <Button
            {...settingsControlProps(entry, "hosts", { runtime: String(summary.total) })}
            variant="outline"
            size="sm"
            onClick={() => setOpen(true)}
          >
            Show all {summary.total} hosts
          </Button>
          <Dialog open={open} onOpenChange={setOpen}>
            <DialogContent
              {...settingsOverlayProps(entry, "hosts")}
              className="flex max-h-[min(85vh,40rem)] flex-col overflow-hidden sm:max-w-lg"
            >
              <CentralSettingHostsList setting={setting} entry={entry} />
            </DialogContent>
          </Dialog>
        </div>
      )}
    </section>
  );
}

/** One host: its name and status pill in two columns, and the reason under a host that cannot apply. */
function HostRow({ host }: { host: CentralSettingHost }) {
  const applies = host.status === "applies";
  return (
    <li className="grid grid-cols-[minmax(0,1fr)_auto] items-start gap-x-3 gap-y-0.5">
      <span className="truncate">{centralSettingHostLabel(host)}</span>
      <Badge
        className={
          applies
            ? "border-transparent bg-success/15 text-success"
            : `border-transparent bg-warning/15 ${WARNING_TEXT_CLASS}`
        }
      >
        {applies ? <CheckIcon aria-hidden /> : <TriangleAlertIcon aria-hidden />}
        {applies ? "Applies" : "Cannot apply"}
      </Badge>
      {!applies && (
        <p className="col-start-1 text-xs text-muted-foreground">
          {centralSettingReasonText(host.reason)}
        </p>
      )}
    </li>
  );
}

/**
 * The full host list for one setting: a header and filters that stay put, a scrolling list of
 * rows, and a footer with the range and the pager.
 */
function CentralSettingHostsList({
  setting,
  entry,
}: {
  setting: CentralSetting;
  entry: CentralSettingEntry;
}) {
  const [status, setStatus] = useState<CentralSettingHostFilter>("all");
  const [query, setQuery] = useState("");
  const [offset, setOffset] = useState(0);
  const pageSize = CENTRAL_SETTING_HOST_PAGE_SIZE;
  const { data, error, isLoading, isPlaceholderData } = useCentralSettingHosts({
    name: setting.name,
    status,
    query,
    offset,
    limit: pageSize,
  });
  const total = data?.total ?? 0;
  const shown = data?.hosts.length ?? 0;
  const searchShown = setting.host_summary.total > CENTRAL_SETTING_HOST_SEARCH_LIMIT;
  const pagerShown = total > pageSize;

  function chooseStatus(value: string) {
    const filter = FILTERS.find((option) => option === value);
    if (filter) {
      setStatus(filter);
      setOffset(0);
    }
  }

  return (
    <>
      <DialogHeader className="shrink-0">
        <DialogTitle>{setting.title} hosts</DialogTitle>
        <DialogDescription>
          Every connected host, and whether it applies this setting.
        </DialogDescription>
      </DialogHeader>
      {searchShown && (
        <div className="flex shrink-0 flex-col gap-3">
          <Input
            type="search"
            {...settingsControlProps(entry, "search")}
            placeholder="Search by name"
            value={query}
            onChange={(event) => {
              setQuery(event.target.value);
              setOffset(0);
            }}
          />
          <Tabs value={status} onValueChange={chooseStatus}>
            <TabsList {...settingsControlProps(entry, "status")}>
              {FILTERS.map((filter) => (
                <TabsTrigger key={filter} value={filter}>
                  {CENTRAL_SETTING_HOST_FILTER_LABELS[filter]}{" "}
                  {centralSettingHostFilterCount(setting.host_summary, filter)}
                </TabsTrigger>
              ))}
            </TabsList>
          </Tabs>
        </div>
      )}
      {error && (
        <p role="alert" className="shrink-0 text-sm text-destructive">
          Couldn&apos;t load the hosts. Close this list and open it again.
        </p>
      )}
      <div className="flex min-h-0 flex-1 flex-col overflow-y-auto">
        {isLoading && <p className="text-sm text-muted-foreground">Loading...</p>}
        {data && (
          <ul
            aria-label={`${setting.title} host list`}
            className={`flex flex-col gap-2 text-sm ${isPlaceholderData ? "opacity-60" : ""}`}
          >
            {data.hosts.map((host) => (
              <HostRow key={host.host_id} host={host} />
            ))}
          </ul>
        )}
      </div>
      <div className="flex shrink-0 items-center justify-between gap-3 text-xs text-muted-foreground">
        <span>{data ? centralSettingHostRangeText(offset, shown, total) : ""}</span>
        {pagerShown && (
          <div className="flex gap-2">
            <Button
              {...settingsControlProps(entry, "previous")}
              variant="outline"
              size="sm"
              disabled={offset === 0 || isPlaceholderData}
              onClick={() => setOffset(Math.max(0, offset - pageSize))}
            >
              Previous
            </Button>
            <Button
              {...settingsControlProps(entry, "next")}
              variant="outline"
              size="sm"
              disabled={offset + pageSize >= total || isPlaceholderData}
              onClick={() => setOffset(offset + pageSize)}
            >
              Next
            </Button>
          </div>
        )}
      </div>
    </>
  );
}
