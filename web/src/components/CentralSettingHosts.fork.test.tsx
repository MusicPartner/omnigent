import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useCentralSettingHosts } from "@/hooks/forkCentralSettings";
import type { CentralSetting, CentralSettingHostPage } from "@/lib/forkCentralSettings";
import { CentralSettingHostSummary } from "./CentralSettingHosts";

vi.mock("@/hooks/forkCentralSettings", () => ({
  useCentralSettingHosts: vi.fn(),
}));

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
  pinned_reason: null,
  applies: "now",
  stricter_locally: true,
  host_summary: {
    total: 100,
    applies: 98,
    unsupported: 2,
    exceptions: [
      {
        host_id: "h1",
        name: "Build host",
        status: "unsupported",
        reason: "Runs an older client that cannot apply central settings.",
      },
    ],
    exceptions_total: 2,
  },
} as CentralSetting;

function page(overrides: Partial<CentralSettingHostPage> = {}): CentralSettingHostPage {
  return {
    name: "outbound_privacy",
    total: 2,
    offset: 0,
    limit: 50,
    hosts: [
      { host_id: "h1", name: "Build host", status: "unsupported", reason: "Older client." },
      { host_id: "h2", name: "", status: "applies", reason: null },
    ],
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

function openAllHosts() {
  fireEvent.click(screen.getByRole("button", { name: "Show all hosts" }));
  return within(screen.getByRole("dialog"));
}

beforeEach(() => {
  vi.clearAllMocks();
  mockPage(page());
});
afterEach(cleanup);

describe("CentralSettingHostSummary", () => {
  it("shows the counts and the exceptions, then the rest as a count", () => {
    render(<CentralSettingHostSummary setting={setting} />);
    expect(screen.getByText("Applies on 98 of 100 hosts · 2 cannot apply")).toBeVisible();
    expect(screen.getByText("Build host")).toBeVisible();
    expect(
      screen.getByText("Runs an older client that cannot apply central settings."),
    ).toBeVisible();
    expect(screen.getByText("and 1 more")).toBeVisible();
  });

  it("does not load the host list until the dialog opens", () => {
    render(<CentralSettingHostSummary setting={setting} />);
    expect(useCentralSettingHosts).not.toHaveBeenCalled();
  });

  it("opens a searchable list of every host from Show all hosts", () => {
    render(<CentralSettingHostSummary setting={setting} />);
    const dialog = openAllHosts();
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

  it("searches by name and returns to the first page", () => {
    mockPage(page({ total: 120 }));
    render(<CentralSettingHostSummary setting={setting} />);
    const dialog = openAllHosts();
    fireEvent.click(dialog.getByRole("button", { name: "Next" }));
    expect(lastQuery()).toMatchObject({ offset: 50 });
    fireEvent.change(dialog.getByRole("searchbox", { name: "Search hosts by name" }), {
      target: { value: "build" },
    });
    expect(lastQuery()).toMatchObject({ query: "build", offset: 0 });
  });

  it("filters by status and returns to the first page", () => {
    mockPage(page({ total: 120 }));
    render(<CentralSettingHostSummary setting={setting} />);
    const dialog = openAllHosts();
    fireEvent.click(dialog.getByRole("button", { name: "Next" }));
    fireEvent.click(dialog.getByRole("radio", { name: "Cannot apply" }));
    expect(lastQuery()).toMatchObject({ status: "unsupported", offset: 0 });
  });

  it("pages forward and back by the page size", () => {
    mockPage(page({ total: 120 }));
    render(<CentralSettingHostSummary setting={setting} />);
    const dialog = openAllHosts();
    expect(dialog.getByRole("button", { name: "Previous" })).toBeDisabled();
    fireEvent.click(dialog.getByRole("button", { name: "Next" }));
    expect(lastQuery()).toMatchObject({ offset: 50, limit: 50 });
    fireEvent.click(dialog.getByRole("button", { name: "Previous" }));
    expect(lastQuery()).toMatchObject({ offset: 0 });
  });

  it("does not page past the last host", () => {
    mockPage(page({ total: 2 }));
    render(<CentralSettingHostSummary setting={setting} />);
    const dialog = openAllHosts();
    expect(dialog.getByRole("button", { name: "Next" })).toBeDisabled();
    expect(dialog.getByText("Showing 1–2 of 2")).toBeVisible();
  });

  it("says when no host matches the search", () => {
    mockPage(page({ total: 0, hosts: [] }));
    render(<CentralSettingHostSummary setting={setting} />);
    const dialog = openAllHosts();
    expect(dialog.getByText("No hosts match")).toBeVisible();
  });

  it("shows a load failure in the dialog", () => {
    mockPage(undefined, new Error("503 Service Unavailable"));
    render(<CentralSettingHostSummary setting={setting} />);
    const dialog = openAllHosts();
    expect(dialog.getByRole("alert")).toHaveTextContent("503 Service Unavailable");
  });

  it("omits the more line when every exception is listed", () => {
    render(
      <CentralSettingHostSummary
        setting={
          {
            ...setting,
            host_summary: { ...setting.host_summary, exceptions_total: 1 },
          } as CentralSetting
        }
      />,
    );
    expect(screen.queryByText(/more$/)).toBeNull();
  });
});
