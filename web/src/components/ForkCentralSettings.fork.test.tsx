import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  useCentralSettingHosts,
  useCentralSettings,
  useSaveCentralSetting,
} from "@/hooks/forkCentralSettings";
import type { CentralSetting } from "@/lib/forkCentralSettings";
import { ForkCentralSettings } from "./ForkCentralSettings";

vi.mock("@/hooks/forkCentralSettings", () => ({
  useCentralSettings: vi.fn(),
  useSaveCentralSetting: vi.fn(),
  useCentralSettingHosts: vi.fn(),
}));

const mutate = vi.fn();

const NO_HOSTS = { total: 0, applies: 0, unsupported: 0, exceptions: [], exceptions_total: 0 };

function boolSetting(overrides: Partial<Extract<CentralSetting, { value_type: "bool" }>> = {}) {
  return {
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
    host_summary: NO_HOSTS,
    ...overrides,
  } as CentralSetting;
}

const onlyOnSetting = boolSetting({
  name: "credentials_fail_closed",
  title: "Fail closed on credentials",
  description: "Stop runners that cannot read their credentials.",
  allowed_values: [true],
  stricter_locally: false,
  mode: "host_decides",
});

const secretSetting = boolSetting({
  name: "request_secret",
  title: "Request secrets",
  description: "Allow runners to request secrets from the host.",
  allowed_values: [true, false],
  stricter_locally: false,
});

const listSetting = {
  name: "azure_devops_hosts",
  title: "Azure DevOps hosts",
  description: "Server hosts runners may use.",
  value_type: "string_list",
  modes: ["host_decides", "enforced"],
  mode: "host_decides",
  value: ["devops.example.com"],
  allowed_values: null,
  pinned: false,
  pinned_source: null,
  pinned_key: null,
  applies: "new_sessions",
  stricter_locally: false,
  host_summary: NO_HOSTS,
} as CentralSetting;

const numberSetting = {
  ...boolSetting({ name: "example_number", title: "Example number" }),
  value_type: "number",
  value: 200000,
  minimum: 100000,
  maximum: null,
  unit: "tokens",
} as CentralSetting;

const textSetting = {
  ...boolSetting({ name: "example_text", title: "Example text" }),
  value_type: "text",
  value: "cli",
  max_length: 40,
} as CentralSetting;

const choiceSetting = {
  ...textSetting,
  name: "example_choice",
  title: "Example choice",
  value: "low",
  allowed_values: ["low", "high"],
} as CentralSetting;

function mockSettings(settings: CentralSetting[]) {
  vi.mocked(useCentralSettings).mockReturnValue({
    data: settings,
    error: null,
    isLoading: false,
  } as never);
}

function row(name: string) {
  return within(screen.getByTestId(`central-setting-${name}`));
}

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(useSaveCentralSetting).mockReturnValue({
    mutate,
    isPending: false,
    error: null,
  } as never);
  vi.mocked(useCentralSettingHosts).mockReturnValue({
    data: undefined,
    error: null,
    isLoading: false,
    isPlaceholderData: false,
  } as never);
});
afterEach(cleanup);

describe("ForkCentralSettings", () => {
  it("renders one row per setting with title, description and mode control", () => {
    mockSettings([boolSetting(), listSetting]);
    render(<ForkCentralSettings />, { wrapper: MemoryRouter });
    expect(screen.getByTestId("settings-group-central-settings")).toBeInTheDocument();
    expect(
      row("outbound_privacy").getByText("Turn off telemetry and update checks."),
    ).toBeVisible();
    expect(row("outbound_privacy").getByRole("radio", { name: "Host decides" })).toBeVisible();
    expect(row("outbound_privacy").getByRole("radio", { name: "Enforced" })).toBeVisible();
    expect(row("azure_devops_hosts").getByRole("textbox")).toHaveValue("devops.example.com");
  });

  it("shows only on, not a switch, when Enforced can only turn the setting on", () => {
    mockSettings([onlyOnSetting]);
    render(<ForkCentralSettings />, { wrapper: MemoryRouter });
    expect(row("credentials_fail_closed").getByRole("switch")).toBeVisible();

    fireEvent.click(row("credentials_fail_closed").getByRole("radio", { name: "Enforced" }));
    expect(row("credentials_fail_closed").queryByRole("switch")).toBeNull();
    expect(row("credentials_fail_closed").getByText("On for every host")).toBeVisible();

    fireEvent.click(row("credentials_fail_closed").getByRole("button", { name: "Save" }));
    expect(mutate).toHaveBeenCalledWith({
      name: "credentials_fail_closed",
      update: { mode: "enforced", value: true },
    });
  });

  it("keeps a normal switch for a setting whose allowed values are both", () => {
    mockSettings([secretSetting]);
    render(<ForkCentralSettings />, { wrapper: MemoryRouter });
    fireEvent.click(row("request_secret").getByRole("radio", { name: "Enforced" }));
    expect(row("request_secret").getByRole("switch", { name: "Request secrets" })).toBeVisible();
  });

  it("saves a toggled switch with the chosen mode", () => {
    mockSettings([boolSetting()]);
    render(<ForkCentralSettings />, { wrapper: MemoryRouter });
    const save = row("outbound_privacy").getByRole("button", { name: "Save" });
    expect(save).toBeDisabled();

    fireEvent.click(row("outbound_privacy").getByRole("switch"));
    fireEvent.click(row("outbound_privacy").getByRole("radio", { name: "Enforced" }));
    fireEvent.click(save);
    expect(mutate).toHaveBeenCalledWith({
      name: "outbound_privacy",
      update: { mode: "enforced", value: true },
    });
  });

  it("saves edited list entries, one per line, without blank lines", () => {
    mockSettings([listSetting]);
    render(<ForkCentralSettings />, { wrapper: MemoryRouter });
    fireEvent.change(row("azure_devops_hosts").getByRole("textbox"), {
      target: { value: " a.example.com \n\n b.example.com " },
    });
    fireEvent.click(row("azure_devops_hosts").getByRole("button", { name: "Save" }));
    expect(mutate).toHaveBeenCalledWith({
      name: "azure_devops_hosts",
      update: { mode: "host_decides", value: ["a.example.com", "b.example.com"] },
    });
  });

  it.each([
    [numberSetting, "150000", 150000],
    [textSetting, "sdk", "sdk"],
  ])("prefills and saves the field of $name once Enforced is chosen", (setting, typed, value) => {
    mockSettings([setting]);
    render(<ForkCentralSettings />, { wrapper: MemoryRouter });
    expect(row(setting.name).queryByRole("textbox")).toBeNull();
    expect(row(setting.name).getByText(/^Nothing is enforced/)).toBeVisible();
    fireEvent.click(row(setting.name).getByRole("radio", { name: "Enforced" }));
    const field = row(setting.name).getByRole("textbox", { name: setting.title });
    expect(field).toHaveValue(String(setting.value));
    fireEvent.change(field, { target: { value: typed } });
    fireEvent.click(row(setting.name).getByRole("button", { name: "Save" }));
    expect(mutate).toHaveBeenCalledWith({
      name: setting.name,
      update: { mode: "enforced", value },
    });
  });

  it("shows a number's unit and limits beside its field", () => {
    mockSettings([{ ...numberSetting, mode: "enforced" }]);
    render(<ForkCentralSettings />, { wrapper: MemoryRouter });
    expect(row("example_number").getByText("tokens, at least 100,000")).toBeVisible();
  });

  it("offers a text setting's allowed values as a choice", () => {
    mockSettings([{ ...choiceSetting, mode: "enforced" }]);
    render(<ForkCentralSettings />, { wrapper: MemoryRouter });
    const choice = row("example_choice").getByRole("combobox", { name: "Example choice" });
    expect(choice).toHaveTextContent("low");
    fireEvent.click(choice);
    fireEvent.click(screen.getByRole("option", { name: "high" }));
    fireEvent.click(row("example_choice").getByRole("button", { name: "Save" }));
    expect(mutate).toHaveBeenCalledWith({
      name: "example_choice",
      update: { mode: "enforced", value: "high" },
    });
  });

  it.each([
    [numberSetting, "Enforced · 200,000 tokens"],
    [textSetting, "Enforced · cli"],
  ])("shows a pinned $name read-only", (setting, text) => {
    mockSettings([{ ...setting, pinned: true, mode: "enforced" }]);
    render(<ForkCentralSettings />, { wrapper: MemoryRouter });
    expect(screen.queryByRole("textbox")).toBeNull();
    expect(screen.queryByRole("button", { name: "Save" })).toBeNull();
    expect(
      row(setting.name).getByText((_, element) => element?.textContent === text),
    ).toBeVisible();
  });

  it("shows no value for a number the server configuration leaves to hosts", () => {
    mockSettings([{ ...numberSetting, pinned: true }]);
    render(<ForkCentralSettings />, { wrapper: MemoryRouter });
    expect(row("example_number").getByText(/Nothing is enforced/)).toBeVisible();
    expect(row("example_number").queryByText(/200,000/)).toBeNull();
  });

  it("shows a pinned setting read-only with the reason", () => {
    mockSettings([
      boolSetting({
        pinned: true,
        pinned_source: "Set by the server configuration",
        pinned_key: "central_settings.outbound_privacy",
        value: true,
        mode: "enforced",
      }),
    ]);
    render(<ForkCentralSettings />, { wrapper: MemoryRouter });
    expect(screen.queryByRole("switch")).toBeNull();
    expect(screen.queryByRole("button", { name: "Save" })).toBeNull();
    expect(
      row("outbound_privacy").getByText(
        (_, element) =>
          element?.tagName === "P" &&
          element.textContent ===
            "Set by the server configuration: central_settings.outbound_privacy",
      ),
    ).toBeVisible();
    expect(row("outbound_privacy").getByText("central_settings.outbound_privacy").tagName).toBe(
      "CODE",
    );
    expect(
      row("outbound_privacy").getByText((_, element) => element?.textContent === "Enforced · On"),
    ).toBeVisible();
  });

  it("summarises the hosts and groups the ones that cannot apply by reason", () => {
    vi.mocked(useCentralSettingHosts).mockReturnValue({
      data: {
        name: "outbound_privacy",
        total: 2,
        offset: 0,
        limit: 50,
        hosts: [
          {
            host_id: "h2",
            name: "Old host",
            status: "unsupported",
            reason: "runs an older client that cannot apply central settings.",
          },
        ],
      },
      error: null,
      isLoading: false,
      isPlaceholderData: false,
    } as never);
    mockSettings([
      boolSetting({
        host_summary: {
          total: 100,
          applies: 98,
          unsupported: 2,
          exceptions: [],
          exceptions_total: 2,
        },
      }),
    ]);
    render(<ForkCentralSettings />, { wrapper: MemoryRouter });
    const hosts = screen.getByRole("region", { name: "Outbound privacy hosts" });
    expect(within(hosts).getByText(/^Applies on 98 of 100 hosts · 2 cannot apply/)).toBeVisible();
    const failure = within(hosts).getByRole("listitem");
    expect(failure).toHaveTextContent(
      "Old host: Runs an older client that cannot apply central settings",
    );
    expect(failure).toHaveClass("text-[#8f5c0a]", "dark:text-warning");
    expect(within(hosts).getByText("and 1 more cannot apply")).toBeVisible();
    expect(within(hosts).getByRole("button", { name: "Show all 100 hosts" })).toBeVisible();
  });

  it("lists two hosts that share a name as two hosts", () => {
    const consoleError = vi.spyOn(console, "error").mockImplementation(() => undefined);
    const reason = "runs an older client that cannot apply central settings.";
    vi.mocked(useCentralSettingHosts).mockReturnValue({
      data: {
        name: "outbound_privacy",
        total: 2,
        offset: 0,
        limit: 50,
        hosts: [
          { host_id: "h1", name: "Build host", status: "unsupported", reason },
          { host_id: "h2", name: "Build host", status: "unsupported", reason },
        ],
      },
      error: null,
      isLoading: false,
      isPlaceholderData: false,
    } as never);
    mockSettings([
      boolSetting({
        host_summary: { total: 2, applies: 0, unsupported: 2, exceptions: [], exceptions_total: 2 },
      }),
    ]);
    render(<ForkCentralSettings />, { wrapper: MemoryRouter });
    const hosts = screen.getByRole("region", { name: "Outbound privacy hosts" });
    expect(within(hosts).getByRole("listitem")).toHaveTextContent(
      "Build host and Build host: Runs an older client",
    );
    const keyWarnings = consoleError.mock.calls.filter((args) => args.join(" ").includes("key"));
    consoleError.mockRestore();
    expect(keyWarnings).toEqual([]);
  });

  it("says when every host applies, with no exception list", () => {
    mockSettings([
      boolSetting({
        host_summary: { total: 3, applies: 3, unsupported: 0, exceptions: [], exceptions_total: 0 },
      }),
    ]);
    render(<ForkCentralSettings />, { wrapper: MemoryRouter });
    expect(row("outbound_privacy").getByText(/^Applies on all 3 hosts/)).toBeVisible();
    expect(row("outbound_privacy").queryByRole("listitem")).toBeNull();
    expect(row("outbound_privacy").queryByText(/more$/)).toBeNull();
  });

  it("says when no host is connected", () => {
    mockSettings([boolSetting()]);
    render(<ForkCentralSettings />, { wrapper: MemoryRouter });
    expect(row("outbound_privacy").getByText(/^No hosts connected/)).toBeVisible();
  });

  it("says once which settings a host may tighten", () => {
    mockSettings([listSetting, boolSetting(), onlyOnSetting]);
    const { unmount } = render(<ForkCentralSettings />, { wrapper: MemoryRouter });
    const note = screen.getByText(/A host can be stricter/);
    expect(note).toHaveTextContent("Outbound privacy");
    expect(note).not.toHaveTextContent(listSetting.title);
    unmount();

    mockSettings([listSetting]);
    render(<ForkCentralSettings />, { wrapper: MemoryRouter });
    expect(screen.queryByText(/A host can be stricter/)).toBeNull();
  });

  it("shows a save error inline in its row", () => {
    vi.mocked(useSaveCentralSetting).mockReturnValue({
      mutate,
      isPending: false,
      error: new Error("This setting is pinned by the server configuration."),
    } as never);
    mockSettings([boolSetting()]);
    render(<ForkCentralSettings />, { wrapper: MemoryRouter });
    expect(row("outbound_privacy").getByRole("alert")).toHaveTextContent("pinned by the server");
  });

  it("shows a load failure and loads the settings again on request", () => {
    const refetch = vi.fn();
    vi.mocked(useCentralSettings).mockReturnValue({
      data: undefined,
      error: new Error("503 Service Unavailable"),
      isLoading: false,
      isFetching: false,
      refetch,
    } as never);
    render(<ForkCentralSettings />, { wrapper: MemoryRouter });
    expect(screen.getByRole("alert")).toHaveTextContent("Couldn't load central settings.");
    expect(screen.queryByText(/503/)).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(refetch).toHaveBeenCalledTimes(1);
  });
});
