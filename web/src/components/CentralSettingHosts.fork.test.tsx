import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useCentralSettingHosts } from "@/hooks/forkCentralSettings";
import type {
  CentralSetting,
  CentralSettingHost,
  CentralSettingHostPage,
} from "@/lib/forkCentralSettings";
import { CENTRAL_SETTING_ENTRIES } from "@/pages/settings/search/catalog/forkSettings";
import { CentralSettingHostSummary } from "./CentralSettingHosts";

vi.mock("@/hooks/forkCentralSettings", () => ({
  useCentralSettingHosts: vi.fn(),
}));

const ENTRY = CENTRAL_SETTING_ENTRIES.entry("outbound_privacy");

const setting = {
  name: "outbound_privacy",
  title: "Outbound privacy",
  description: "Turn off telemetry and update checks.",
  value_type: "bool",
  modes: ["host_decides", "enforced"],
  mode: "host_decides",
  value: false,
  allowed_values: null,
  pinned: false,
  pinned_source: null,
  pinned_key: null,
  applies: "now",
  stricter_locally: true,
  host_summary: {
    total: 100,
    applies: 98,
    unsupported: 2,
    exceptions: [],
    exceptions_total: 2,
  },
} as CentralSetting;

/** A setting whose summary covers `total` hosts, `unsupported` of which cannot apply. */
function settingWithHosts(total: number, unsupported: number): CentralSetting {
  return {
    ...setting,
    host_summary: {
      total,
      applies: total - unsupported,
      unsupported,
      exceptions: [],
      exceptions_total: unsupported,
    },
  } as CentralSetting;
}

function host(
  hostId: string,
  name: string,
  status: CentralSettingHost["status"],
  reason: string | null = null,
): CentralSettingHost {
  return { host_id: hostId, name, status, reason };
}

function page(overrides: Partial<CentralSettingHostPage> = {}): CentralSettingHostPage {
  return {
    name: "outbound_privacy",
    total: 2,
    offset: 0,
    limit: 50,
    hosts: [host("h1", "Build host", "unsupported", "Older client."), host("h2", "", "applies")],
    ...overrides,
  };
}

function mockPage(data: CentralSettingHostPage | undefined, error: Error | null = null) {
  vi.mocked(useCentralSettingHosts).mockReturnValue({
    data,
    error,
    isLoading: false,
    isPlaceholderData: false,
  } as never);
}

/** The arguments of the most recent hook call. */
function lastQuery(): unknown {
  const calls = vi.mocked(useCentralSettingHosts).mock.calls;
  return calls[calls.length - 1]?.[0];
}

function openAllHosts(label: string) {
  fireEvent.click(screen.getByRole("button", { name: label }));
  return within(screen.getByRole("dialog"));
}

beforeEach(() => {
  vi.clearAllMocks();
  mockPage(page());
});
afterEach(cleanup);

describe("CentralSettingHostSummary with no hosts", () => {
  it("says no host is connected and loads nothing", () => {
    render(<CentralSettingHostSummary entry={ENTRY} setting={settingWithHosts(0, 0)} />);
    expect(screen.getByText(/^No hosts connected/)).toBeVisible();
    expect(screen.queryByRole("button")).toBeNull();
    expect(useCentralSettingHosts).not.toHaveBeenCalled();
  });
});

describe("CentralSettingHostSummary with one to five hosts", () => {
  it.each(["now", "new_sessions"] as const)(
    "says on one line where the setting applies and when (%s)",
    (applies) => {
      const one = { ...settingWithHosts(1, 0), applies };
      render(<CentralSettingHostSummary entry={ENTRY} setting={one} />);
      const line = screen.getByText(/^Applies on 1 host · takes effect/);
      expect(line).toHaveTextContent(
        applies === "now" ? "at once" : "when a session starts or is resumed",
      );
      expect(useCentralSettingHosts).not.toHaveBeenCalled();
    },
  );
});

describe("CentralSettingHostSummary with hosts that cannot apply", () => {
  it("counts them once and quietly while hosts decide, with the names only in the list", () => {
    render(<CentralSettingHostSummary entry={ENTRY} setting={setting} />);
    const line = screen.getByText(/^2 hosts cannot apply this · takes effect/);
    expect(line).toHaveClass("text-muted-foreground");
    expect(line.querySelector("svg")).toBeNull();
    expect(screen.queryByText(/Build host|Older client/)).toBeNull();
    expect(useCentralSettingHosts).not.toHaveBeenCalled();
    expect(openAllHosts("Show hosts (100)").getByText("Build host")).toBeVisible();
  });

  it("warns, in words too, when an enforced setting does not reach a host", () => {
    const enforced = { ...settingWithHosts(4, 1), mode: "enforced" } as CentralSetting;
    render(<CentralSettingHostSummary entry={ENTRY} setting={enforced} />);
    const warning = screen.getByText("Enforced, but 1 host cannot apply this");
    expect(warning).toHaveClass("text-[#8f5c0a]", "dark:text-warning");
    expect(warning.querySelector("svg")).not.toBeNull();
  });

  it("does not warn when an enforced setting reaches every host", () => {
    const enforced = { ...settingWithHosts(4, 0), mode: "enforced" } as CentralSetting;
    render(<CentralSettingHostSummary entry={ENTRY} setting={enforced} />);
    expect(screen.getByText(/^Applies on all 4 hosts/)).toBeVisible();
    expect(screen.queryByText(/Enforced, but/)).toBeNull();
  });

  it("names even a single host that applies the setting in the list", () => {
    mockPage(page({ total: 1, hosts: [host("h9", "only-host", "applies")] }));
    render(<CentralSettingHostSummary entry={ENTRY} setting={settingWithHosts(1, 0)} />);
    expect(openAllHosts("Show hosts (1)").getByText("only-host")).toBeVisible();
  });
});

describe("CentralSettingHostSummary host dialog", () => {
  it("opens a searchable list of every host from the button", () => {
    render(<CentralSettingHostSummary entry={ENTRY} setting={setting} />);
    const dialog = openAllHosts("Show hosts (100)");
    expect(dialog.getByRole("heading", { name: "Outbound privacy hosts" })).toBeVisible();
    expect(lastQuery()).toEqual({
      name: "outbound_privacy",
      status: "all",
      query: "",
      offset: 0,
      limit: 50,
    });
    const list = within(dialog.getByRole("list", { name: "Outbound privacy host list" }));
    expect(list.getByText("Build host")).toBeVisible();
    expect(list.getByText("Older client.")).toBeVisible();
    expect(list.getByText("Cannot apply")).toBeVisible();
    expect(list.getByText("Applies")).toBeVisible();
  });

  it("gives the two statuses different tones", () => {
    render(<CentralSettingHostSummary entry={ENTRY} setting={setting} />);
    const dialog = openAllHosts("Show hosts (100)");
    const list = within(dialog.getByRole("list", { name: "Outbound privacy host list" }));
    expect(list.getByText("Applies")).toHaveClass("text-success");
    expect(list.getByText("Cannot apply")).toHaveClass("text-[#8f5c0a]", "dark:text-warning");
  });

  it("searches by name and returns to the first page", () => {
    mockPage(page({ total: 120 }));
    render(<CentralSettingHostSummary entry={ENTRY} setting={setting} />);
    const dialog = openAllHosts("Show hosts (100)");
    fireEvent.click(dialog.getByRole("button", { name: "Next" }));
    expect(lastQuery()).toMatchObject({ offset: 50 });
    fireEvent.change(dialog.getByRole("searchbox", { name: "Search hosts by name" }), {
      target: { value: "build" },
    });
    expect(lastQuery()).toMatchObject({ query: "build", offset: 0 });
  });

  it("filters by status and returns to the first page", () => {
    mockPage(page({ total: 120 }));
    render(<CentralSettingHostSummary entry={ENTRY} setting={setting} />);
    const dialog = openAllHosts("Show hosts (100)");
    fireEvent.click(dialog.getByRole("button", { name: "Next" }));
    fireEvent.mouseDown(dialog.getByRole("tab", { name: "Cannot apply 2" }));
    expect(lastQuery()).toMatchObject({ status: "unsupported", offset: 0 });
  });

  it("counts the hosts on each filter segment so a failure is never hidden on a later page", () => {
    render(<CentralSettingHostSummary entry={ENTRY} setting={setting} />);
    const dialog = openAllHosts("Show hosts (100)");
    expect(dialog.getByRole("tab", { name: "All 100" })).toBeVisible();
    expect(dialog.getByRole("tab", { name: "Applies 98" })).toBeVisible();
    expect(dialog.getByRole("tab", { name: "Cannot apply 2" })).toBeVisible();
  });

  it("hides the search and status filter for ten hosts or fewer", () => {
    mockPage(page({ total: 8 }));
    render(<CentralSettingHostSummary entry={ENTRY} setting={settingWithHosts(8, 1)} />);
    const dialog = openAllHosts("Show hosts (8)");
    expect(dialog.queryByRole("searchbox")).toBeNull();
    expect(dialog.queryByRole("tablist", { name: "Host status" })).toBeNull();
  });

  it("shows the search and status filter above ten hosts", () => {
    render(<CentralSettingHostSummary entry={ENTRY} setting={setting} />);
    const dialog = openAllHosts("Show hosts (100)");
    expect(dialog.getByRole("searchbox", { name: "Search hosts by name" })).toBeVisible();
    expect(dialog.getByRole("tablist", { name: "Host status" })).toBeVisible();
  });

  it("pages forward and back by the page size when there is more than one page", () => {
    mockPage(page({ total: 120 }));
    render(<CentralSettingHostSummary entry={ENTRY} setting={setting} />);
    const dialog = openAllHosts("Show hosts (100)");
    expect(dialog.getByText("Showing 1–2 of 120")).toBeVisible();
    expect(dialog.getByRole("button", { name: "Previous" })).toBeDisabled();
    fireEvent.click(dialog.getByRole("button", { name: "Next" }));
    expect(lastQuery()).toMatchObject({ offset: 50, limit: 50 });
    fireEvent.click(dialog.getByRole("button", { name: "Previous" }));
    expect(lastQuery()).toMatchObject({ offset: 0 });
  });

  it("hides the range, Previous and Next when every host fits on one page", () => {
    mockPage(page({ total: 2 }));
    render(<CentralSettingHostSummary entry={ENTRY} setting={setting} />);
    const dialog = openAllHosts("Show hosts (100)");
    expect(dialog.queryByRole("button", { name: "Next" })).toBeNull();
    expect(dialog.queryByRole("button", { name: "Previous" })).toBeNull();
    expect(dialog.queryByText(/Showing/)).toBeNull();
  });

  it("says when no host matches the search", () => {
    mockPage(page({ total: 0, hosts: [] }));
    render(<CentralSettingHostSummary entry={ENTRY} setting={setting} />);
    const dialog = openAllHosts("Show hosts (100)");
    expect(dialog.getByText("No hosts match")).toBeVisible();
  });

  it("shows a load failure in the dialog", () => {
    mockPage(undefined, new Error("503 Service Unavailable"));
    render(<CentralSettingHostSummary entry={ENTRY} setting={setting} />);
    const dialog = openAllHosts("Show hosts (100)");
    expect(dialog.getByRole("alert")).toHaveTextContent("Couldn't load the hosts.");
    expect(dialog.queryByText(/503/)).toBeNull();
  });
});
