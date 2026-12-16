import { useState } from "react";

import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { RadioGroupSegment, RadioGroupSegmented } from "@/components/ui/radio-group";
import { useCentralSettingHosts } from "@/hooks/forkCentralSettings";
import {
  CENTRAL_SETTING_HOST_FILTER_LABELS,
  CENTRAL_SETTING_HOST_PAGE_SIZE,
  centralSettingHostRangeText,
  centralSettingHostSummaryText,
  type CentralSetting,
  type CentralSettingHost,
  type CentralSettingHostFilter,
} from "@/lib/forkCentralSettings";

const FILTERS: CentralSettingHostFilter[] = ["all", "applies", "unsupported"];

/**
 * Under a setting: the host counts, the few hosts that cannot apply it, and a dialog that
 * pages through every host. The inline part stays the same size however many hosts connect.
 */
export function CentralSettingHostSummary({ setting }: { setting: CentralSetting }) {
  const [open, setOpen] = useState(false);
  const summary = setting.host_summary;
  if (summary.total === 0) {
    return <p className="text-sm text-muted-foreground">No hosts connected.</p>;
  }
  const hiddenExceptions = summary.exceptions_total - summary.exceptions.length;
  return (
    <section aria-label={`${setting.title} hosts`} className="flex flex-col gap-2 text-sm">
      <p>{centralSettingHostSummaryText(summary)}</p>
      {summary.exceptions.length > 0 && (
        <ul className="flex flex-col gap-2">
          {summary.exceptions.map((host) => (
            <CannotApplyRow key={host.host_id} host={host} />
          ))}
        </ul>
      )}
      {hiddenExceptions > 0 && (
        <p className="text-xs text-muted-foreground">and {hiddenExceptions} more</p>
      )}
      <div>
        <Button variant="outline" size="sm" onClick={() => setOpen(true)}>
          Show all hosts
        </Button>
      </div>
      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent className="sm:max-w-lg">
          <CentralSettingHostsList setting={setting} />
        </DialogContent>
      </Dialog>
    </section>
  );
}

function CannotApplyRow({ host }: { host: CentralSettingHost }) {
  return (
    <li className="flex flex-col gap-0.5">
      <div className="flex gap-2">
        <span>{host.name || host.host_id}</span>
        <span className="text-muted-foreground">Cannot apply</span>
      </div>
      {host.reason && <p className="text-xs text-muted-foreground">{host.reason}</p>}
    </li>
  );
}

/** The full host list for one setting: a name search, a status filter and paged rows. */
function CentralSettingHostsList({ setting }: { setting: CentralSetting }) {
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

  function chooseStatus(value: string) {
    const filter = FILTERS.find((option) => option === value);
    if (filter) {
      setStatus(filter);
      setOffset(0);
    }
  }

  return (
    <>
      <DialogHeader>
        <DialogTitle>{setting.title} hosts</DialogTitle>
        <DialogDescription>
          Every connected host, and whether it applies this setting.
        </DialogDescription>
      </DialogHeader>
      <div className="flex flex-col gap-3">
        <Input
          type="search"
          aria-label="Search hosts by name"
          placeholder="Search by name"
          value={query}
          onChange={(event) => {
            setQuery(event.target.value);
            setOffset(0);
          }}
        />
        <RadioGroupSegmented
          aria-label="Host status"
          value={status}
          onValueChange={chooseStatus}
          className="self-start"
        >
          {FILTERS.map((filter) => (
            <RadioGroupSegment key={filter} value={filter}>
              {CENTRAL_SETTING_HOST_FILTER_LABELS[filter]}
            </RadioGroupSegment>
          ))}
        </RadioGroupSegmented>
        {error && (
          <p role="alert" className="text-sm text-destructive">
            {error.message}
          </p>
        )}
        {isLoading && <p className="text-sm text-muted-foreground">Loading...</p>}
        {data && (
          <ul
            aria-label={`${setting.title} host list`}
            className={`flex flex-col gap-2 text-sm ${isPlaceholderData ? "opacity-60" : ""}`}
          >
            {data.hosts.map((host) => (
              <li key={host.host_id} className="flex flex-col gap-0.5">
                <div className="flex gap-2">
                  <span>{host.name || host.host_id}</span>
                  <span className="text-muted-foreground">
                    {host.status === "applies" ? "Applies" : "Cannot apply"}
                  </span>
                </div>
                {host.reason && <p className="text-xs text-muted-foreground">{host.reason}</p>}
              </li>
            ))}
          </ul>
        )}
        <div className="flex items-center justify-between gap-3 text-xs text-muted-foreground">
          <span>{data ? centralSettingHostRangeText(offset, shown, total) : ""}</span>
          <div className="flex gap-2">
            <Button
              variant="outline"
              size="sm"
              disabled={offset === 0 || isPlaceholderData}
              onClick={() => setOffset(Math.max(0, offset - pageSize))}
            >
              Previous
            </Button>
            <Button
              variant="outline"
              size="sm"
              disabled={offset + pageSize >= total || isPlaceholderData}
              onClick={() => setOffset(offset + pageSize)}
            >
              Next
            </Button>
          </div>
        </div>
      </div>
    </>
  );
}
