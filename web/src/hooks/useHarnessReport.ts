import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  fetchHarnessReport,
  latestCheckTime,
  reportIdForHarness,
  updateHarnessOnHost,
  type HarnessReportRow,
  type HarnessVersionView,
} from "@/lib/harnessReport";

/** Query key prefix for one host's harness version report. */
export function harnessReportQueryKey(hostId: string): readonly unknown[] {
  return ["harness-report", hostId];
}

/**
 * The host's harness version report. Fetched on demand only: `enabled` is false
 * while the `harness_install` feature is off, so no request is sent then. Latest
 * versions are requested only when `checkLatest` is set.
 */
export function useHarnessReport(hostId: string | null, enabled: boolean, checkLatest: boolean) {
  return useQuery({
    queryKey: [...harnessReportQueryKey(hostId ?? ""), checkLatest],
    queryFn: () => fetchHarnessReport(hostId as string, checkLatest),
    enabled: enabled && hostId !== null,
    staleTime: 60_000,
    refetchOnWindowFocus: false,
    // The installed report stays up while the latest check loads, but never another host's.
    placeholderData: (previous, previousQuery) =>
      previousQuery?.queryKey[1] === hostId ? previous : undefined,
  });
}

/** The report's row for a settings harness slug, as that harness runs the program. */
function reportRowFor(rows: HarnessReportRow[], harness: string): HarnessReportRow | undefined {
  const found = rows.find((candidate) => candidate.harness === reportIdForHarness(harness));
  // The Copilot terminal can run another version of the program than the row's ACP agent.
  return harness === "copilot-native" && found?.terminal ? { ...found, ...found.terminal } : found;
}

/** The Copilot terminal's row, from the installed report the Harnesses page loads. */
export function useCopilotTerminalRow(hostId: string, enabled: boolean) {
  const report = useHarnessReport(hostId, enabled, false);
  return {
    row: reportRowFor(report.data?.harnesses ?? [], "copilot-native"),
    loading: report.isLoading,
  };
}

/** Update one harness on a host, then refresh that host's report. */
export function useUpdateHarness() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ hostId, harness, force }: { hostId: string; harness: string; force: boolean }) =>
      updateHarnessOnHost(hostId, harness, force),
    onSuccess: (outcome, { hostId }) => {
      if (outcome.kind === "updated") {
        void queryClient.invalidateQueries({ queryKey: harnessReportQueryKey(hostId) });
      }
    },
  });
}

/** The settings list's view of one host's harness versions. */
export interface HarnessVersions {
  /** False while the `harness_install` feature is off or no host is selected. */
  enabled: boolean;
  /** True when the host predates the report, so the feature is hidden for it. */
  hidden: boolean;
  /** True while a latest-version check is in flight. */
  checking: boolean;
  /** Epoch milliseconds of the newest registry check in the report (cached or fresh), or null. */
  checkedAt: number | null;
  /** Plain-words warning about the last load or check, or null. */
  checkWarning: string | null;
  /** Sends the failed request again; absent when the warning is not a failed request. */
  retry?: () => void;
  /** Runs the latest-version check, or re-runs it when one already ran. */
  checkForUpdates: () => void;
  /** The version line for a settings harness slug; null when the host does not report it. */
  forHarness: (harness: string) => HarnessVersionView | null;
}

/**
 * Harness versions for the selected host. Installed versions load when the section
 * opens; latest versions load only after "Check for updates". An update refreshes
 * the report, and its refusal or failure is kept per harness.
 */
export function useHarnessVersions(hostId: string | null, enabled: boolean): HarnessVersions {
  // The check, a refused update and a failure belong to the host they ran on, not to the page.
  const [checkedHostId, setCheckedHostId] = useState<string | null>(null);
  const checkLatest = hostId !== null && checkedHostId === hostId;
  const report = useHarnessReport(hostId, enabled, checkLatest);
  const update = useUpdateHarness();
  const [busy, setBusy] = useState<{
    hostId: string;
    harness: string;
    runningSessions: number | null;
  } | null>(null);
  const [failure, setFailure] = useState<{
    hostId: string;
    harness: string;
    message: string;
  } | null>(null);

  const rows: HarnessReportRow[] = report.data?.harnesses ?? [];
  const hidden = report.isSuccess && report.data === null;
  const failedLookups = rows.filter((row) => row.latest_error !== null).length;

  const attemptUpdate = (harness: string, force: boolean) => {
    if (hostId === null) return;
    setFailure(null);
    update.mutate(
      { hostId, harness, force },
      {
        onSuccess: (outcome) =>
          setBusy(
            outcome.kind === "busy"
              ? { hostId, harness, runningSessions: outcome.runningSessions }
              : null,
          ),
        onError: (error) => setFailure({ hostId, harness, message: error.message }),
      },
    );
  };

  const forHarness = (harness: string): HarnessVersionView | null => {
    const id = reportIdForHarness(harness);
    const row = reportRowFor(rows, harness);
    if (row === undefined) return null;
    const busyHere = busy?.hostId === hostId && busy.harness === id ? busy : null;
    const failureHere = failure?.hostId === hostId && failure.harness === id ? failure : null;
    return {
      row,
      updating:
        update.isPending && update.variables?.hostId === hostId && update.variables.harness === id,
      busy: busyHere ? { runningSessions: busyHere.runningSessions } : null,
      failure: failureHere ? failureHere.message : null,
      onUpdate: () => attemptUpdate(id, false),
      onUpdateAnyway: () => attemptUpdate(id, true),
    };
  };

  let checkWarning: string | null = null;
  if (report.isError) {
    checkWarning = checkLatest ? "Couldn't check for updates." : "Couldn't load harness versions.";
  } else if (checkLatest && failedLookups > 0) {
    checkWarning = `Couldn't check ${failedLookups} ${
      failedLookups === 1 ? "harness" : "harnesses"
    }. Try again later.`;
  }

  return {
    enabled: enabled && hostId !== null,
    hidden,
    checking: checkLatest && report.isFetching,
    checkedAt: latestCheckTime(rows),
    checkWarning,
    retry: report.isError ? () => void report.refetch() : undefined,
    checkForUpdates: () => {
      if (checkLatest) void report.refetch();
      else setCheckedHostId(hostId);
    },
    forHarness,
  };
}
