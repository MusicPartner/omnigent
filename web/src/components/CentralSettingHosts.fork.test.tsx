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

/** The options of the most recent hook call, such as whether the query is enabled. */
function lastOptions(): unknown {
  const calls = vi.mocked(useCentralSettingHosts).mock.calls;
  return calls[calls.length - 1]?.[1];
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
    expect(screen.getByText("No hosts connected.")).toBeVisible();
    expect(lastOptions()).toEqual({ enabled: false });
  });
});

describe("CentralSettingHostSummary with one to five hosts", () => {
  it("names the one applying host inline", () => {
    mockPage(page({ total: 1, hosts: [host("h9", "only-host", "applies")] }));
    render(<CentralSettingHostSummary entry={ENTRY} setting={settingWithHosts(1, 0)} />);
    expect(screen.getByText("Applies on only-host")).toBeVisible();
    expect(screen.queryByRole("button", { name: /Show all/ })).toBeNull();
  });

  it("names the applying hosts and lists the one that cannot apply, grouped by reason", () => {
    mockPage(
      page({
        total: 4,
        hosts: [
          host("a", "host-a", "applies"),
          host("b", "host-b", "applies"),
          host("c", "host-c", "applies"),
          host("d", "dev-laptop", "unsupported", "the setting needs the flag on the host."),
        ],
      }),
    );
    render(<CentralSettingHostSummary entry={ENTRY} setting={settingWithHosts(4, 1)} />);
    expect(lastOptions()).toEqual({ enabled: true });
    expect(lastQuery()).toEqual({
      name: "outbound_privacy",
      status: "all",
      query: "",
      offset: 0,
      limit: 5,
    });
    expect(screen.getByText("Applies on host-a, host-b, host-c")).toBeVisible();
    expect(screen.getByRole("listitem")).toHaveTextContent(
      "dev-laptop: The setting needs the flag on the host",
    );
    expect(screen.queryByRole("button", { name: /Show all/ })).toBeNull();
  });

  it("shows the count until the names arrive", () => {
    mockPage(undefined);
    render(<CentralSettingHostSummary entry={ENTRY} setting={settingWithHosts(3, 0)} />);
    expect(screen.getByText("Applies on all 3 hosts")).toBeVisible();
  });
});

describe("CentralSettingHostSummary with many hosts", () => {
  it("shows the counts, the unsupported hosts grouped by reason, and a Show all button", () => {
    render(<CentralSettingHostSummary entry={ENTRY} setting={setting} />);
    expect(screen.getByText("Applies on 98 of 100 hosts · 2 cannot apply")).toBeVisible();
    expect(lastOptions()).toEqual({ enabled: true });
    expect(lastQuery()).toEqual({
      name: "outbound_privacy",
      status: "unsupported",
      query: "",
      offset: 0,
      limit: 50,
    });
    expect(screen.getByRole("listitem")).toHaveTextContent("Build host: Older client");
    expect(screen.getByText("and 1 more cannot apply")).toBeVisible();
    expect(screen.getByRole("button", { name: "Show all 100 hosts" })).toBeVisible();
  });

  it("fetches no unsupported hosts when none cannot apply", () => {
    render(<CentralSettingHostSummary entry={ENTRY} setting={settingWithHosts(120, 0)} />);
    expect(lastOptions()).toEqual({ enabled: false });
  });

  it("groups seven unsupported hosts by their two reasons, names truncated", () => {
    const reasonA = "runs an older client.";
    const reasonB = "is offline for updates";
    mockPage(
      page({
        total: 7,
        hosts: [
          host("1", "a1", "unsupported", reasonA),
          host("2", "a2", "unsupported", reasonA),
          host("3", "a3", "unsupported", reasonA),
          host("4", "a4", "unsupported", reasonA),
          host("5", "b1", "unsupported", reasonB),
          host("6", "b2", "unsupported", reasonB),
          host("7", "b3", "unsupported", reasonB),
        ],
      }),
    );
    render(<CentralSettingHostSummary entry={ENTRY} setting={settingWithHosts(120, 7)} />);
    const [older, offline] = screen.getAllByRole("listitem");
    expect(older).toHaveTextContent("a1, a2, a3 and 1 more: Runs an older client");
    expect(offline).toHaveTextContent("b1, b2 and b3: Is offline for updates");
    expect(within(older).getByText("a1")).toHaveClass("whitespace-nowrap");
    expect(older.querySelector("svg")).not.toBeNull();
    expect(older).toHaveClass("text-[#8f5c0a]", "dark:text-warning");
    expect(screen.queryByText(/and \d+ more cannot apply/)).toBeNull();
  });

  it("labels Show all with the host count above five hosts", () => {
    render(<CentralSettingHostSummary entry={ENTRY} setting={settingWithHosts(6, 0)} />);
    expect(screen.getByRole("button", { name: "Show all 6 hosts" })).toBeVisible();
  });
});

describe("CentralSettingHostSummary host dialog", () => {
  it("opens a searchable list of every host from Show all hosts", () => {
    render(<CentralSettingHostSummary entry={ENTRY} setting={setting} />);
    const dialog = openAllHosts("Show all 100 hosts");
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
    const dialog = openAllHosts("Show all 100 hosts");
    const list = within(dialog.getByRole("list", { name: "Outbound privacy host list" }));
    expect(list.getByText("Applies")).toHaveClass("text-success");
    expect(list.getByText("Cannot apply")).toHaveClass("text-[#8f5c0a]", "dark:text-warning");
  });

  it("searches by name and returns to the first page", () => {
    mockPage(page({ total: 120 }));
    render(<CentralSettingHostSummary entry={ENTRY} setting={setting} />);
    const dialog = openAllHosts("Show all 100 hosts");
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
    const dialog = openAllHosts("Show all 100 hosts");
    fireEvent.click(dialog.getByRole("button", { name: "Next" }));
    fireEvent.mouseDown(dialog.getByRole("tab", { name: "Cannot apply 2" }));
    expect(lastQuery()).toMatchObject({ status: "unsupported", offset: 0 });
  });

  it("counts the hosts on each filter segment so a failure is never hidden on a later page", () => {
    render(<CentralSettingHostSummary entry={ENTRY} setting={setting} />);
    const dialog = openAllHosts("Show all 100 hosts");
    expect(dialog.getByRole("tab", { name: "All 100" })).toBeVisible();
    expect(dialog.getByRole("tab", { name: "Applies 98" })).toBeVisible();
    expect(dialog.getByRole("tab", { name: "Cannot apply 2" })).toBeVisible();
  });

  it("hides the search and status filter for ten hosts or fewer", () => {
    mockPage(page({ total: 8 }));
    render(<CentralSettingHostSummary entry={ENTRY} setting={settingWithHosts(8, 1)} />);
    const dialog = openAllHosts("Show all 8 hosts");
    expect(dialog.queryByRole("searchbox")).toBeNull();
    expect(dialog.queryByRole("tablist", { name: "Host status" })).toBeNull();
  });

  it("shows the search and status filter above ten hosts", () => {
    render(<CentralSettingHostSummary entry={ENTRY} setting={setting} />);
    const dialog = openAllHosts("Show all 100 hosts");
    expect(dialog.getByRole("searchbox", { name: "Search hosts by name" })).toBeVisible();
    expect(dialog.getByRole("tablist", { name: "Host status" })).toBeVisible();
  });

  it("pages forward and back by the page size when there is more than one page", () => {
    mockPage(page({ total: 120 }));
    render(<CentralSettingHostSummary entry={ENTRY} setting={setting} />);
    const dialog = openAllHosts("Show all 100 hosts");
    expect(dialog.getByText("Showing 1–2 of 120")).toBeVisible();
    expect(dialog.getByRole("button", { name: "Previous" })).toBeDisabled();
    fireEvent.click(dialog.getByRole("button", { name: "Next" }));
    expect(lastQuery()).toMatchObject({ offset: 50, limit: 50 });
    fireEvent.click(dialog.getByRole("button", { name: "Previous" }));
    expect(lastQuery()).toMatchObject({ offset: 0 });
  });

  it("hides Previous and Next when every host fits on one page", () => {
    mockPage(page({ total: 2 }));
    render(<CentralSettingHostSummary entry={ENTRY} setting={setting} />);
    const dialog = openAllHosts("Show all 100 hosts");
    expect(dialog.queryByRole("button", { name: "Next" })).toBeNull();
    expect(dialog.queryByRole("button", { name: "Previous" })).toBeNull();
    expect(dialog.getByText("Showing 1–2 of 2")).toBeVisible();
  });

  it("says when no host matches the search", () => {
    mockPage(page({ total: 0, hosts: [] }));
    render(<CentralSettingHostSummary entry={ENTRY} setting={setting} />);
    const dialog = openAllHosts("Show all 100 hosts");
    expect(dialog.getByText("No hosts match")).toBeVisible();
  });

  it("shows a load failure in the dialog", () => {
    mockPage(undefined, new Error("503 Service Unavailable"));
    render(<CentralSettingHostSummary entry={ENTRY} setting={setting} />);
    const dialog = openAllHosts("Show all 100 hosts");
    expect(dialog.getByRole("alert")).toHaveTextContent("503 Service Unavailable");
  });
});
