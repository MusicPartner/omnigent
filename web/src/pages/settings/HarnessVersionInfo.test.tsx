import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import type { ReactElement } from "react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { TooltipProvider } from "@/components/ui/tooltip";
import type { HarnessVersions } from "@/hooks/useHarnessReport";
import type { HarnessVersionView } from "@/lib/harnessReport";
import {
  HarnessVersionCheck,
  HarnessVersionFooter,
  HarnessVersionWarning,
} from "@/pages/settings/HarnessVersionInfo";
import { HARNESS_VERSION_ENTRIES } from "@/pages/settings/search/catalog/forkSettings";
import { harnessReportRow as row } from "@/test/forkSettingFixtures";

afterEach(() => cleanup());

const CHECKED_AT = "2026-12-16T22:47:03+00:00";
const ENTRY = HARNESS_VERSION_ENTRIES.entry("codex-native");

function renderWithTooltips(ui: ReactElement) {
  return render(<TooltipProvider delayDuration={0}>{ui}</TooltipProvider>, {
    wrapper: MemoryRouter,
  });
}

function view(overrides: Partial<HarnessVersionView> = {}): HarnessVersionView {
  return {
    row: row(),
    updating: false,
    busy: null,
    failure: null,
    onUpdate: vi.fn(),
    onUpdateAnyway: vi.fn(),
    ...overrides,
  };
}

function versions(overrides: Partial<HarnessVersions> = {}): HarnessVersions {
  return {
    enabled: true,
    hidden: false,
    checking: false,
    checkedAt: null,
    checkWarning: null,
    checkForUpdates: vi.fn(),
    forHarness: () => null,
    ...overrides,
  };
}

describe("HarnessVersionFooter, one case per footer state", () => {
  it("not checked, meets minimum: Installed on the left, Supported on the right", () => {
    renderWithTooltips(<HarnessVersionFooter entry={ENTRY} version={view()} />);
    expect(screen.getByText("Installed 2.1.349")).toBeTruthy();
    expect(screen.getByText("Supported")).toBeTruthy();
    expect(screen.queryByRole("button")).toBeNull();
  });

  it("below minimum: a warning pill with the short label, and Update when the host allows it", () => {
    renderWithTooltips(
      <HarnessVersionFooter
        entry={ENTRY}
        version={view({
          row: row({
            installed_version: "0.120.0",
            minimum_version: "0.137.0",
            status: "too-old",
            can_update: true,
          }),
        })}
      />,
    );
    expect(screen.getByText("Installed 0.120.0")).toBeTruthy();
    expect(screen.getByText("Needs 0.137.0+")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Update Codex" })).toBeTruthy();
  });

  it("checked and current: Latest in success tone", () => {
    renderWithTooltips(
      <HarnessVersionFooter
        entry={ENTRY}
        version={view({
          row: row({ latest_version: "2.1.349", latest_checked_at: CHECKED_AT }),
        })}
      />,
    );
    expect(screen.getByText("Latest")).toBeTruthy();
    expect(screen.queryByRole("button")).toBeNull();
  });

  it.each([true, false])(
    "explains how to update a newer version when can_update is %s",
    (canUpdate) => {
      renderWithTooltips(
        <HarnessVersionFooter
          entry={ENTRY}
          version={view({
            row: row({
              status: "update-available",
              latest_version: "2.1.400",
              latest_checked_at: CHECKED_AT,
              can_update: canUpdate,
            }),
          })}
        />,
      );
      expect(screen.getByText("2.1.400 available")).toBeTruthy();
      expect(screen.queryByRole("button", { name: "Update Codex" }) !== null).toBe(canUpdate);
      expect(screen.queryByText("Update manually on this host") !== null).toBe(!canUpdate);
    },
  );

  it("names the command that updates GitHub Copilot", () => {
    renderWithTooltips(
      <HarnessVersionFooter
        entry={ENTRY}
        version={view({
          row: row({
            harness: "acp:copilot-cli",
            status: "update-available",
            latest_version: "1.0.131",
            latest_checked_at: CHECKED_AT,
            can_update: false,
          }),
        })}
      />,
    );
    expect(screen.getByText('Run "copilot update" on this host')).toBeTruthy();
  });

  it("breaks a long path in a failed update instead of widening the card", () => {
    renderWithTooltips(
      <HarnessVersionFooter entry={ENTRY} version={view({ failure: "C:\\very\\long\\path" })} />,
    );
    expect(screen.getByRole("alert")).toHaveClass("[overflow-wrap:anywhere]", "min-w-0");
  });

  it("check failed for this harness: a muted Couldn't check, and no badge", () => {
    renderWithTooltips(
      <HarnessVersionFooter
        entry={ENTRY}
        version={view({
          row: row({ latest_error: "URLError", latest_checked_at: CHECKED_AT }),
        })}
      />,
    );
    expect(screen.getByText("Installed 2.1.349")).toBeTruthy();
    expect(screen.getByText("Couldn't check")).toBeTruthy();
  });

  it("keeps Needs X+ for a below-minimum harness whose check failed, not Couldn't check", () => {
    renderWithTooltips(
      <HarnessVersionFooter
        entry={ENTRY}
        version={view({
          row: row({
            installed_version: "0.120.0",
            minimum_version: "0.137.0",
            status: "too-old",
            latest_error: "URLError",
            latest_checked_at: CHECKED_AT,
          }),
        })}
      />,
    );
    expect(screen.getByText("Needs 0.137.0+")).toBeTruthy();
    expect(screen.queryByText("Couldn't check")).toBeNull();
  });

  it("gives Supported and Latest the same green as the Configured label", () => {
    const { unmount } = renderWithTooltips(<HarnessVersionFooter entry={ENTRY} version={view()} />);
    const supportedClass = screen.getByText("Supported").parentElement?.className ?? "";
    expect(supportedClass).toContain("text-green-600 dark:text-green-400");
    unmount();
    renderWithTooltips(
      <HarnessVersionFooter
        entry={ENTRY}
        version={view({ row: row({ latest_version: "2.1.349", latest_checked_at: CHECKED_AT }) })}
      />,
    );
    const latestClass = screen.getByText("Latest").parentElement?.className ?? "";
    expect(latestClass).toContain("text-green-600 dark:text-green-400");
  });

  it("renders nothing for an uninstalled harness", () => {
    const { container } = renderWithTooltips(
      <HarnessVersionFooter
        entry={ENTRY}
        version={view({
          row: row({ status: "missing", installed_version: null }),
        })}
      />,
    );
    expect(container.textContent).toBe("");
  });

  it("gives the installed version a focusable tooltip with the full detail", async () => {
    renderWithTooltips(
      <HarnessVersionFooter
        entry={ENTRY}
        version={view({
          row: row({ latest_version: "2.1.349", latest_checked_at: CHECKED_AT }),
        })}
      />,
    );
    fireEvent.focus(screen.getByText("Installed 2.1.349"));
    expect((await screen.findByRole("tooltip")).textContent).toMatch(
      /^Installed 2\.1\.349 · latest 2\.1\.349 · checked \d{2}:\d{2}$/,
    );
  });

  it("gives an unchecked row the not-checked wording in its tooltip", async () => {
    renderWithTooltips(<HarnessVersionFooter entry={ENTRY} version={view()} />);
    fireEvent.focus(screen.getByText("Installed 2.1.349"));
    expect((await screen.findByRole("tooltip")).textContent).toBe(
      "Installed 2.1.349 · minimum 2.1.161 · not checked for newer versions",
    );
  });

  it("runs the update without following the card link", () => {
    const onUpdate = vi.fn();
    renderWithTooltips(
      <HarnessVersionFooter
        entry={ENTRY}
        version={view({
          row: row({ status: "too-old", minimum_version: "0.137.0", can_update: true }),
          onUpdate,
        })}
      />,
    );
    const notCancelled = fireEvent.click(screen.getByRole("button", { name: "Update Codex" }));
    expect(onUpdate).toHaveBeenCalledTimes(1);
    expect(notCancelled).toBe(false);
  });

  it("disables the action and labels it while the update runs", () => {
    renderWithTooltips(
      <HarnessVersionFooter
        entry={ENTRY}
        version={view({
          row: row({ status: "too-old", minimum_version: "0.137.0", can_update: true }),
          updating: true,
        })}
      />,
    );
    const button = screen.getByRole("button", { name: "Updating Codex" }) as HTMLButtonElement;
    expect(button.disabled).toBe(true);
  });

  it("offers Update anyway when sessions are running, and reports the count", () => {
    const onUpdateAnyway = vi.fn();
    renderWithTooltips(
      <HarnessVersionFooter
        entry={ENTRY}
        version={view({ busy: { runningSessions: 2 }, onUpdateAnyway })}
      />,
    );
    expect(screen.getByRole("alert").textContent).toContain("2 sessions are running");
    fireEvent.click(screen.getByRole("button", { name: "Update anyway" }));
    expect(onUpdateAnyway).toHaveBeenCalledTimes(1);
  });

  it("shows a failed update once, in plain words", () => {
    renderWithTooltips(
      <HarnessVersionFooter
        entry={ENTRY}
        version={view({ failure: "the installer exited with 1" })}
      />,
    );
    expect(screen.getAllByRole("alert")).toHaveLength(1);
    expect(screen.getByRole("alert").textContent).toBe(
      "Couldn't update Codex: the installer exited with 1",
    );
  });
});

describe("HarnessVersionCheck, the header text in each state", () => {
  it("renders nothing while the feature is off or the host predates the report", () => {
    const { container: off } = renderWithTooltips(
      <HarnessVersionCheck versions={versions({ enabled: false })} />,
    );
    expect(off.textContent).toBe("");
    cleanup();
    const { container: hidden } = renderWithTooltips(
      <HarnessVersionCheck versions={versions({ hidden: true })} />,
    );
    expect(hidden.textContent).toBe("");
  });

  it("says Not checked for updates before any check ran", () => {
    renderWithTooltips(<HarnessVersionCheck versions={versions()} />);
    expect(screen.getByText("Not checked for updates")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Check for updates" })).toBeTruthy();
  });

  it("says Checked with the clock time once a check ran", () => {
    renderWithTooltips(
      <HarnessVersionCheck
        versions={versions({ checkedAt: new Date(2026, 0, 1, 9, 5).getTime() })}
      />,
    );
    expect(screen.getByText("Checked 09:05")).toBeTruthy();
  });

  it("says Checking while a check runs, and disables the control", () => {
    renderWithTooltips(<HarnessVersionCheck versions={versions({ checking: true })} />);
    expect(screen.getByText("Checking…")).toBeTruthy();
    const button = screen.getByRole("button", {
      name: "Checking for updates",
    }) as HTMLButtonElement;
    expect(button.disabled).toBe(true);
  });

  it("runs the check from the header control", () => {
    const checkForUpdates = vi.fn();
    renderWithTooltips(<HarnessVersionCheck versions={versions({ checkForUpdates })} />);
    fireEvent.click(screen.getByRole("button", { name: "Check for updates" }));
    expect(checkForUpdates).toHaveBeenCalledTimes(1);
  });

  it("keeps the control free of red text and alerts in every state", () => {
    renderWithTooltips(
      <HarnessVersionCheck
        versions={versions({
          checkedAt: new Date(2026, 0, 1, 9, 5).getTime(),
          checkWarning: "Couldn't check 3 harnesses. Try again later.",
        })}
      />,
    );
    expect(screen.queryByRole("alert")).toBeNull();
    expect(screen.queryByText(/Couldn't check/)).toBeNull();
  });
});

describe("HarnessVersionWarning", () => {
  it("renders nothing without a load or check warning", () => {
    const { container } = render(<HarnessVersionWarning versions={versions()} />);
    expect(container.textContent).toBe("");
  });

  it("shows a check warning once as a muted status line", () => {
    render(
      <HarnessVersionWarning
        versions={versions({ checkWarning: "Couldn't check 3 harnesses. Try again later." })}
      />,
    );
    expect(screen.getByRole("status").textContent).toBe(
      "Couldn't check 3 harnesses. Try again later.",
    );
    expect(screen.queryByRole("alert")).toBeNull();
  });
});

describe("HarnessVersionWarning after a failed request", () => {
  it("offers the same request again as a button", () => {
    const retry = vi.fn();
    renderWithTooltips(
      <HarnessVersionWarning
        versions={versions({ checkWarning: "Couldn't load harness versions.", retry })}
      />,
    );

    fireEvent.click(screen.getByRole("button", { name: "Try again" }));

    expect(retry).toHaveBeenCalledTimes(1);
  });

  it("takes the header control's place, so the request has one button", () => {
    const failed = versions({ checkWarning: "Couldn't load harness versions.", retry: vi.fn() });
    renderWithTooltips(
      <>
        <HarnessVersionCheck versions={failed} />
        <HarnessVersionWarning versions={failed} />
      </>,
    );

    expect(screen.getAllByRole("button").map((button) => button.textContent)).toEqual([
      "Try again",
    ]);
  });

  it("has no button for a warning that nothing can retry now", () => {
    render(
      <HarnessVersionWarning
        versions={versions({ checkWarning: "Couldn't check 3 harnesses. Try again later." })}
      />,
    );

    expect(screen.queryByRole("button")).toBeNull();
  });
});
