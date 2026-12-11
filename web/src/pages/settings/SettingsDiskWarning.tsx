import { TriangleAlertIcon } from "lucide-react";
import type { Host } from "@/hooks/useHosts";
import { hostDiskWarning } from "@/lib/hostDiskStatus";

/** The host's low-disk warning with its per-volume lines; nothing while the disk is fine. */
export function DiskWarningDetails({ host, className }: { host: Host; className: string }) {
  const warning = hostDiskWarning(host);
  if (!warning) return null;
  return (
    <div role="status" className={className}>
      <p className="flex items-center gap-1.5 font-medium">
        <TriangleAlertIcon className="size-4" aria-hidden />
        {warning}
      </p>
      {host.disk_status?.volumes
        .filter((v) => v.level !== "normal")
        .map((v) => (
          <p key={v.path} className="mt-1 text-xs">
            {v.path}: {(v.free_bytes / 1024 ** 3).toFixed(1)} GiB free of{" "}
            {(v.total_bytes / 1024 ** 3).toFixed(0)} GiB.
          </p>
        ))}
      <p className="mt-1 text-xs">Free space to keep git writes and sessions working.</p>
    </div>
  );
}
